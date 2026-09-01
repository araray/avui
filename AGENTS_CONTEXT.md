# AGENTS_CONTEXT.md — AVUI project handoff

**Always keep this document current.** Any agent doing work on this repo must
update it before committing: current state, decisions made, known gaps, next
steps. Last updated: 2026-09-01 (through R43; M0 complete, M1a rendering
primitives done,
M1b backend contract + frame pipeline done, M1c Unicode text engine done —
**M1 COMPLETE**; M2a tag algebra done; M2b style/theme engine done;
M2c layout engine + core container policies done; M2d focus/input/events/
commands + pipeline wiring done — **M2 COMPLETE**; M3a widget base contract
+ reactive properties + registry done; M3b provider core done — manager,
lifecycle FSM, sample envelope, core provider types, freshness mapping;
M3c command/process execution layer + parser library + bounded
buffers/backpressure done; M3d model layer + binding engine + transform
registry done; M3e-1 integrated Label, real container widgets, content clip
chains, and virtualization primitives; M3e-2 Button + ProgressBar complete;
M3e-3 TextInput + focused cursor/privacy complete; M3e-4a TextArea/TextView
bounded text-buffer and wrap-cache substrate complete; M3e-4b TextView complete
and M3e-4c stable multiline edit substrate complete; M3e-4d TextArea complete
and M3e-5 ListView complete; M3e-6 Table complete — all eight baseline C++
widget types are implemented; M3e-7 built-in registry/full-pipeline golden
integration complete; M3e-8 overlay composition, cursor/title precedence, and
composed-root hit testing complete — **M3 COMPLETE**; M4a-1 safe bounded YAML
1.2/JSON source parsing, provenance, closed tags, and exact schema-ID
validation complete; M4a-2 bounded local include composition, aliasing, typed
merge/`!append`, import chains, and typed explicit interpolation complete —
M4b-1 shared generated `avui.app/v1` schema publication and the C++ structural
validator (Table 8.8 stage 5) complete; M4b-2 generated profile metadata and
inert registry/reference validation (stages 6–7) complete; M4c-1 generated
lint catalog and semantic validation (stage 8) complete; M4c-2
executable-artifact classification plus inert trust/capability,
shell/control, source-permission, and declared-path validation (stage 9) is
complete; M4d-1 registered built-in widget config-schema metadata and shared
fragment validation are complete; M4d-2 deterministic off-terminal
construction planning and post-build invariant validation (stage 10) are
complete — the full C++ Table 8.8 pipeline is implemented; Python behavioral
parity now covers safe source/schema-version, bounded local composition,
typed interpolation, structural validation, registry/profile validation, and
closed reference resolution, generated-catalog semantic linting, and inert
security/capability enforcement plus deterministic construction planning and
post-build invariants (stages 1–10), backed by shared C++/Python corpora — the
full Table 8.8 pipeline has cross-runtime parity; the Python `avui` entry point
now exposes full-pipeline `validate`/`check`, canonical `config normalize`,
generated-artifact `schema`, tool/artifact/ABI-status `version`, resolved,
redacted, provenance-rich `inspect`, and direct pure-Python `avui run` paths
for interactive ANSI/VT sessions, render-once/plain-text output, and safe mode.
Interactive execution now constructs the complete provider/transform/model/
widget/binding/command/keymap graph in process and owns terminal restoration;
no Python CLI path launches `avui-run`; M4g-1
completes the backend-neutral typed
capability-discovery contract, deterministic layered merge, and hardened
`TERM=dumb` posture; M4g-2 adds the separate warning-clean ANSI/VT target and
its production POSIX terminal-session/restoration substrate; M4g-3 completes
the direct ANSI/VT Backend transaction, normalized-input, enhancement, and
resize-settle contract; M4g-4 completes bounded live probes, secure per-TERM
cache, late-response filtering, and real PTY/VT-parser conformance; M4g-5
completes the backend-neutral single-writer runtime session, bounded loop,
ordered first-frame/startup/shutdown ownership, and real PTY runtime path;
M4h-1…11 now turn validated plans into typed widget/model/binding/provider
graphs plus native declarative command aliases, tracked live keymaps, and
scalar/stream widget-model shorthand bindings, with named restricted
transforms compiled into the shared live registry and a backend-neutral
mounted runtime host owning ordered activation/restoration, then expose that
host as the real `avui-run` executable; M4i-1 completes Windows Job Object
process-provider execution with owned-tree termination; M4i-2 completes the
preferred Windows Console VT terminal tier, native event translation, and
Win32 runner build path; M4i-3 completes the honest legacy Windows Console API
fallback and typed VT-to-legacy selection; M4i-4 completes scenario-scoped
ConPTY hosting with bounded VT I/O, resize, and owned child-tree teardown —
the C++ Windows tiering of AVUI-BCK-009 is complete; M4j-1 adds native and
pure-Python render-once/plain-text runner paths, selected automatically for
`TERM=dumb`, completing AVUI-BCK-010; M4j-2 exposes the settled layout
derivation through non-executing, provenance-rich text/JSON `explain-layout`
output with bounded selector filtering; M4j-3 adds the read-only, stable
text/JSON `doctor` report across terminal, backend, path, plugin, and secret-
provider readiness, completing AVUI-CLI-011; M4j-4 adds an injected, bounded
secret-provider contract, point-of-use resolution for native runtime
consumers, exact-value output redaction, and real read-only doctor probes,
completing AVUI-CFG-020 (**M4 ACTIVE**).

## Current checkpoint

- **Specification recovery and structural reconciliation are complete.** Files 10–16 have been
  restored into `docs/specs/`, completing the 17-chapter master set. A
  structural inventory finds **669 unique canonical requirement IDs in 38
  areas**, zero duplicate definitions, and complete file-15 traceability for
  every requirement defined in files 00–14. This supersedes every older note
  below that says those chapters are missing or that work is spec-gated.
- The restored files were compared with the prior 00–09 set. Their integration
  revisions were adopted; the existing stronger AVUI-DAT-036 `window` binding
  contract in file 06 was deliberately retained. The old 342-item progress
  denominator is obsolete; `docs/progress_matrix.md` now accounts for all 669.
- The persistence foundation is now cross-runtime through durable storage:
  both runtimes provide the `avui.snapshot/v1` envelope, strict JSON/app/shape/
  bounds validation, canonical SHA-256 integrity, declared-only stable-ID
  capture, four-class redaction, adjacent section migrations, and immutable
  two-phase restore plans. Matching stores resolve platform paths, atomically
  rotate a validated primary to last-known-good backup, recover without startup
  failure, serialize instances with identifying locks, enforce POSIX private
  modes, preserve files on oversize/fault, and coalesce saves. Declarative
  dotted field keys now resolve by longest planned stable-ID prefix, and both
  runtimes expose matching live adapters for property-backed state plus table,
  list/tree, text-anchor, split, and composer compound state. Both declarative
  hosts now load and migrate state before forest construction, apply builder
  values before attachment, and apply mounted values after mount plus drain all
  resulting work before the first interactive frame. They also recapture only
  configured fields after live widget changes, apply injected sensitive-value
  redaction (defaulting safely to exclusion), coalesce writes on the runtime's
  monotonic scheduler, and flush the latest state at clean exit. Native and
  Python runners now expose `--state`/`--no-persist`, declarative relative paths
  resolve from the source that supplied them, live inspection exposes the
  value-free restore/storage report, and `doctor` exposes persistence policy,
  bounds, storage guarantees, and platform permission equivalence. The formal
  file-10 `avui.capability/v1` profile is now a strict typed cross-runtime
  contract backed by a byte-identical published schema and shared parity
  corpus; current-build producers truthfully advertise no unimplemented
  control operations/adapters and add `PLATFORM-SER-013` wherever POSIX private
  modes have no equivalent. Core snapshot persistence is therefore complete.
  The protocol-neutral operation metadata registry, strict
  `avui.control/v1` envelope codec, live 15-class resolver, typed
  inspect/list/get/watch/approval-decision schemas, session/grant registries,
  approval lifecycle, and central-queue dispatcher now match in both runtimes.
  Initial grant checks and audit records occur safely before queue admission,
  while execution and watch delivery retain live authority rechecks. Both
  runtimes now also own the unified `granted` / `denied` /
  `consent-required` policy point, redacted approval creation, bounded parked
  continuations, and exact allow-once resume semantics. The real registered
  `agent-approval` overlay is now connected to that registry and dispatcher in
  both runtimes. The first guarded mutations now perform real typed
  widget/focus/selection/scroll changes through `property.set`, `focus.set`,
  `selection.apply`, and `scroll.to`, plus real provider acquisition requests
  through `provider.refresh`, under their exact scoped grants, live rechecks,
  and the shared policy path. Scroll mutation is reconciled across ScrollView,
  ListView, Table, TreeView, and TextView, including stable anchors and
  base-view-only resolution. Selection replacement is reconciled across
  ListView, Table, TreeView, TextInput, TextArea, and TextView, plus selected
  views and heterogeneous named sets. All 17 Table 11.5 operations are now
  implemented in both runtimes, including model export, snapshot control, and
  the reconciled application/View/session lifecycle dispatcher. Trusted
  declarative approval policy now compiles bounded per-request-class timeout
  defaults and owns persisted, trust/feature/expiry-revalidated remembered
  decisions. Public inspection and revocation plus an exact policy-ID recheck
  immediately before mutation make revocation effective even after consent
  continuation has been queued. CI remains out of scope at the owner's request.
- AVUI-WID-021 is complete in both runtimes. Table, ListView, TextArea, and
  TextView now share one exact widget-local `model.export` schema and route
  explicit destination/format/scope/force requests through the same bounded
  ExportService and AuditLog owners used by the control plane. Table/ListView
  preserve visible filter/sort/column order versus full underlying model order;
  text surfaces snapshot their current content. Atomic no-clobber output,
  explicit force, internal-identity `data.export` audit, pending-command
  completion, teardown cancellation, temporary-file cleanup, and retained
  recovery after provider-lane eviction are mirrored and tested. The restored
  files 05, 10, and 13 are now explicit about the local widget target already
  being the presentation, while model-targeted control requests retain their
  optional/required `presentation` selector rules.
- Durable protocol/operator audit storage now matches in C++ and Python.
  Persistence-enabled declarative hosts attach their live Schema 11.2 tail to
  a private, single-writer `audit/` segment store; hosts without persistent
  state remain filesystem-inert and keep the bounded in-memory trail. Recovery
  verifies exact JSON shapes, application binding, global record offsets and
  digest links, segment digest links, and every retained audit record before
  seeding the live log's record IDs and per-session sequences. Headless host
  inspection exposes only live/durable metadata; verified records remain
  available through the existing audit-log API. Valid requests and their
  initial grant decisions are now recorded before queue submission, queue
  rejection is terminally audited, and execution/delivery still rechecks live
  authority. Consent-required parking/continuation and its operator-facing
  `agent-approval` surface and the complete mutation catalog are now complete.
  Remembered decisions persist in the same version-3
  `avui.session/v1` section, preserve unrelated session fields, and are ignored
  with diagnostics when trust, feature enablement, shape, or expiry is stale.
  Their public inspection/revocation route is value-safe, and the dispatcher
  checks the exact decision ID again immediately before mutation. The next
  control work is native CLI inspect routing and protocol record/replay before
  MCP/AHP adapters, not audit admission, durable storage, prompt presentation,
  or remembered-policy lifecycle.
- Persistence declarations are now reconciled to file 13's exact four-class
  lattice: `public`, `internal`, `sensitive`, and `secret`. The old runtime
  `none` spelling and generated-schema-only `private` spelling were removed;
  C++/Python inspection and the generated app schema now agree. The recovered
  examples were also corrected to require explicit defaults/sensitivity and
  the capture validators now accept their nullable/domain field types. Dotted
  selector resolution and live widget adapters are now implemented, and both
  construction-plan builders retain the validated persistence policy for the
  runtime host. Both hosts now consume that policy for storage, restore,
  redacted capture, timed saving, and clean-exit flush; CLI overrides and
  inspection/doctor projection remain.

- Python external themes are now live in both execution paths. Generic bounded
  YAML 1.2/JSON loading feeds exact theme compilation and stable source
  fingerprints; the interactive declarative host starts application-scoped
  off-thread watching only after startup, atomically applies valid changes on
  the Internal lane, invalidates the full frame, preserves the last good theme
  across invalid input or capacity rejection, and stops before teardown. The
  provider-inert one-frame renderer uses the same bounded initial loader.
- Python now has the same runtime-wide bounded `ThreadExecutor` primitive as
  native AVUI: fixed workers, a bounded non-blocking submission queue, exact
  skip/completion/exception counters, contained task failures, and draining
  idempotent shutdown. This is the off-writer substrate for the active external-
  theme watcher work.
- The current implementation slice forwards every Python application lifecycle
  transition through the declarative host's ordinary direct-event route. The
  canonical event carries exact from/to/reason fields and the state machine's
  own sequence while receiving a distinct event sequence and canonical app
  target address.
- Python's declarative host now also forwards the application-owned
  `ViewRegistry` event records unchanged through that direct route. Selected-
  View activation and shutdown termination therefore share the host journal,
  preserve the registry's canonical address and sequence, and match native
  host behavior.
- Python declarative layout diagnostics now use that event surface too. Bounded
  oscillation reports retain their participant/pass payload, while once-per-
  epoch widget collapse reports resolve the mounted widget's canonical address
  before direct dispatch.
- Python's declarative host now publishes the same routed/direct event record
  to its shared `ChannelHub` after router delivery. View/application/provider/
  command/layout events carry no invented origin; focus and widget events keep
  the mounted widget origin so combined event/tag subscriptions and declarative
  channel providers observe the live graph without duplicate sequences.
- `DeclarativeRuntimeHost.close()` now attempts session, watcher, hook,
  command/keymap, confirmation, binding, provider, and widget-tree cleanup even
  when earlier owners fail. It clears ownership state exactly once and reports
  the original failure or a complete `BaseExceptionGroup` afterward.
- `DeclarativeRuntimeHost` construction now has the same failure discipline.
  Its guarded initializer unwinds only acquired owners in reverse, releases the
  runtime-session claim and application root, preserves caller-owned services,
  and never initializes or shuts down the terminal backend on a pre-start
  failure. Cleanup faults join the original construction error without hiding
  it or stopping later cleanup.
- Python `RuntimeModelGraph` now owns the complete lifetime of its dependency-
  ordered selection and validation projections. Close detaches their host-model
  subscriptions in reverse order, is idempotent, participates in both host
  cleanup paths, and also runs when graph construction fails.
- Python provider construction now has the same failure discipline. A rejected
  current factory result is stopped before registration, later declaration/
  factory/order failures close the accumulated graph and manager, and hostile
  cleanup cannot prevent remaining providers, scopes, or fan-out state from
  being released. The original construction failure remains first.
- Python widget-forest construction now owns every factory result immediately.
  Later configuration, identity, attachment, or forest-invariant failures
  dispose the complete detached forest child-first, including a partially
  attached current widget, before propagating the original error. Forest close
  is terminal, idempotent, and part of both host cleanup paths.
- Python declarative command graphs now remove every tracked keymap binding and
  alias even when one removal raises. Construction cleanup preserves the
  command/keymap construction error first and reports cleanup faults after it;
  close is terminal and idempotent after either outcome.
- Python binding ownership now follows the same rule from the leaf upward.
  `Binding.detach()` attempts every provider/model/widget unsubscribe and timer
  cancellation, `BindingEngine` completes every scope plus its owned transform
  executor, and failed graph construction keeps its original error ahead of
  cleanup faults. Failed managed-binding addition also rolls back a newly
  created executor.
- Python `ThemeFileWatcher` close now attempts both timer cancellation and
  owned-executor shutdown before reporting cleanup faults, never shuts down an
  injected executor, and is terminal after either outcome. A failed scheduler
  registration no longer consumes the watcher's one allowed start.
- Python `RuntimeSession` construction and close now release every registered
  lifecycle step hook, the application-session claim, and the View full-damage
  sink even when several cleanup callbacks fail. The session also snapshots
  and conditionally restores both the `FramePipeline` sequence source and the
  `ViewRegistry` full-damage sink it replaces, so teardown neither retains
  Application/pipeline through stale callbacks nor overwrites a later caller
  replacement. Ownership is cleared before external callbacks, close remains
  terminal after an error, and a setup error stays ahead of cleanup faults.
- Python Application lifecycle and View event observers now return stable,
  detachable handles while preserving snapshot delivery. The declarative host
  removes both handles during normal close and construction unwind; detach
  faults cannot skip the other observer or any later owner.
- Python `WidgetTree.close()` now conditionally detaches the Router diagnostic,
  Focus delivery/diagnostic, and Command event callbacks it installed, while
  preserving callbacks a caller replaced later. Close is terminal and
  exhaustive after faults and drops its retained service/callback graph.
- Python `WidgetTree` construction is now transactional across those shared
  services. A late setup failure removes any acquired reduced-motion observer,
  every exact Router/Focus/Command callback, and a Router–Focus association the
  tree itself installed; cleanup remains exhaustive under hostile removals and
  the original setup error stays first.
- Python `WidgetTree` now also owns the exact StyleEngine association it
  installs into `FramePipeline`. It snapshots the previous association,
  conditionally restores it on close or failed setup, preserves caller
  replacements, and clears its ownership before a hostile restoration call.
- Python `WidgetTree` now applies the same ownership rule to structural Router
  roots and the FramePipeline layout-root/engine pair. It advances those
  associations only while its exact prior installation remains current,
  handles pipeline-internal root clearing during base removal, restores the
  pre-tree values on close, and permanently yields after caller replacement.
- Python `DeclarativeRuntimeHost` now also owns its five built-in command
  handler registrations plus the exact Router View-ID and Layout diagnostic
  callback objects, Focus delivery, and Command event sink. Normal close and
  failed construction remove all of them; caller replacements survive and
  hostile cleanup cannot skip later owners.
- Python `InterruptController.close()` is now terminal and idempotent. It
  clears retained hook and foreground-cancellation callbacks, invalidates any
  outstanding confirmation resolver, releases its Application reference, and
  rejects later operational use. Declarative-host close and failed construction
  invoke it exhaustively without allowing an interrupt cleanup fault to skip
  later owners.
- Python `CallbackComposerExternalEditor.close()` is now terminal and releases
  its host callback while preserving a callback already snapshotted for active
  delivery. Declarative-host teardown clears and closes its internal adapter
  after widget consumers in both normal and failed-construction paths, and an
  editor cleanup fault cannot skip model or application teardown.
- Python `AgentToolInspector` and `AgentDiffView` now release their exact model
  observer registrations on disposal, before invoking later disposal hooks.
  Caller-owned models therefore cannot retain disposed widget graphs, and a
  hostile real-then-failing removal still leaves the observer terminal and the
  widget fully disposed.
- Their unmount paths are now exhaustive too. AgentToolInspector clears and
  attempts its duration timer plus every command handler; AgentDiffView clears
  and attempts every handler. Both release service references before external
  calls, aggregate only afterward, and still proceed through model-observer
  disposal under WidgetTree shutdown.
- Python `Table` and `TextView` now apply that rule to their complete runtime
  service graphs. Command/Router handlers and Table timers/pending-command
  ownership are cleared before callbacks and attempted independently; disposal
  still detaches model/buffer observers and invokes superclass hooks after an
  unmount or finalizer failure.
- Python `TextInput` and `TextArea` now do the same for every Command/Router
  handler and editor service. TextArea disposal independently runs its buffer
  finalizer and superclass hook after hostile detachment; TextInput releases
  validators/clipboard state and both controls reach terminal disposal.
- Python `ListView` and `TreeView` now clear scheduler, renderer, Command,
  Router, and handler ownership before callbacks, attempt every timer/handler
  removal after hostile failures, and still detach their injected model
  observers during terminal disposal.
- Python choice surfaces now exhaustively detach both ownership layers: popup-
  panel Router handlers and the Select/Menu/CommandPalette timer, command,
  Router, focus, mounted-tree, interaction, argument-entry, and model-observer
  state all become terminal even when every cleanup callback fails.
- Python Checkbox/Toggle and RadioGroup now clear Command/Router handler IDs,
  service references, and pointer-option state before callbacks, attempt every
  radio removal after failures, and still invoke superclass disposal.
- Python `Button` now atomically releases both timer owners, pending
  confirmation state, Router handlers, command handler/observer, active-command
  state, queue/Scheduler/services, and busy interaction before independently
  attempting every external cleanup exactly once.
- Python `Dialog` now does the same across all four ownership layers: action-
  widget command handlers, panel Router handlers, layer dismissal routing, and
  owner command/focus/tree/panel/action/pending/invoker/callback state.
- Python `SplitPane` now clears Router/handler ownership and active drag state
  before callbacks, then independently releases any retained pointer capture
  and attempts every Router removal before superclass disposal.
- Python status surfaces now exhaustively detach StatusBar services,
  NotificationCard routing, and every NotificationCenter expiry timer/command/
  overlay reference while preserving terminal unmount semantics.
- Python `Label` and `ProgressBar` now clear marquee/animation Scheduler and
  timer ownership before cancellation, so hostile cancellation is one-shot and
  superclass disposal still runs.
- Python `AgentTranscript` and `AgentComposer` now exhaustively detach their
  subclass ownership before independently invoking TextView/TextArea cleanup.
  Transcript command/model-observer state and composer completion/submission
  timers, cancellation callbacks, command/service references, and submission
  handler all become terminal even when every external callback fails; parent
  handlers and buffer observers are still released, and late async results are
  inert after disposal.
- Python `AgentGraph` now replaces destructor-only model cleanup with an exact
  weak finalizer plus deterministic unmount/disposal. Its timer, command/Router,
  focus/action, detail interaction, logical target maps, model observer, child
  TreeView model subscription, and child TextView buffer observation all reach
  terminal state after hostile failures. Model-removed logical task proxies now
  transfer ownership to WidgetTree until asynchronous unmount and child-first
  disposal complete instead of being discarded in `DISPOSING`.
- Every Python framework-owned explicit surface removal now uses that retained
  retirement path. Choice popups, Dialog visuals and confirmation hosts, plus
  NotificationCenter layers, cards, and history hosts survive through queued
  unmount hooks and child-first disposal; normal close, stale recovery, live
  rebuild, owner teardown, and full-queue fallback no longer discard widgets
  in `DISPOSING` or strand their scopes.
- Python CanvasWidget now releases its runtime-only in-code paint/measure
  callbacks and metadata at unmount/disposal; ChoiceSurface likewise releases
  its model-refresh callback with the rest of its runtime services. Existing
  per-delivery local snapshots still let a callback clear or replace itself
  safely while the active invocation completes, but a caller-held disposed
  widget no longer retains the external callback owner.
- Python `OperationsPaletteCatalog.close()` is now terminal: it clears its
  CommandRegistry/ProviderManager/WidgetTree graph before invoking the exact
  observer finalizer, rejects later projection/population, and cannot repeat a
  hostile real-then-failing removal. `OperationsPaletteBinding` similarly
  clears catalog/palette/context ownership before independently detaching its
  filter observer, pre-filtered mode, and refresh callback. Its callbacks hold
  only weak ownership, active refreshes use local snapshots, failed construction
  rolls back every acquired mutation, and the original construction error stays
  first when cleanup also fails.
- Python `ViewWorkerSupervisor.close()` is now terminal and exhaustive. It
  clears its ViewRegistry/Scheduler/Clock/spawner graph, frame observers,
  entries, activity/reaping scopes, all five timer classes, transports, and
  View-model state before external cleanup; every detach/kill/close/teardown is
  attempted and faults are reported only afterward. Transport and scheduled
  callbacks use weak ownership, so stale deliveries are inert and even a timer
  cancellation rejected before cleanup cannot retain or revive the supervisor.
- Python `WidgetWorkerFacility.close()` now clears its callback table,
  outstanding/deadline state, RuntimeQueue, Scheduler, and owned executor before
  external cleanup, attempts every timer cancellation and executor shutdown,
  and remains terminal after any reported failure. Worker, queued completion,
  and timeout closures carry no user completion callback; failed admission or
  timer registration rolls back callback ownership, late work is inert, and
  supplied lifecycle scopes own the completion deadline in both runtimes.
- Python `SelectionManager.close()` now releases its Application, TagIndex,
  address-resolver owner, and spent claim finalizer in addition to clearing its
  registry. A caller-held closed manager therefore cannot retain the runtime
  graph, while independently held live/frozen `SelectionSet` objects keep the
  exact index/resolver ownership required for their documented continued use.
- Python `ManagedComposerExternalEditor` now has the same explicit terminal
  contract as the callback-only adapter. Close clears both RuntimeSession and
  callback ownership, is idempotent, and makes later edits fail clearly; each
  active edit snapshots both collaborators so terminal mutation cannot
  invalidate the delivery already in progress.
- Python POSIX and Windows View-worker transports now enter terminal state and
  clear RuntimeQueue/callback delivery before native cleanup. POSIX close
  attempts socket shutdown, kill, every thread join, and socket close; Windows
  close falls back to owned-process close when Job termination fails, then
  still joins every thread. Failures are preserved singly or as complete
  ordered groups, and repeated close/terminate/kill/send cannot revive work.
- Python `ProviderManager.close()` now snapshots only immutable provider IDs
  for post-close diagnostics, then releases its Application, EventEmitter,
  wall-clock callback, providers, scopes, fan-out mailboxes, subscribers, and
  observer before residual timer cancellation. Close is terminal after hostile
  stop/cancellation failures, rejects new callback ownership, and is guarded
  against recursive close from provider state/sample callbacks. Delivery paths
  recheck terminal state after every user callback, so reentrant close cannot
  mutate released entries or touch a released Scheduler. Weak-reference tests
  prove that a caller-held closed manager retains none of the Application,
  provider, or callback-owner graph.
- Python `BindingEngine.close()` now snapshots its live bindings/scopes and
  owned executor, clears its Application, endpoint context, transform registry,
  executor, and error callbacks before external detach/teardown, then performs
  every cleanup attempt with the existing ordered aggregation. Closed engines
  reject validation and new callback ownership, and their default error
  boundary is inert if a previously snapshotted delivery reaches it late.
  `RuntimeBindingGraph.close()` also replaces its owned widget endpoint
  registry, so a caller-held closed graph cannot retain the widget forest.
- Python `ModelRegistry.close()` is now terminal and exhaustive. It retains
  only an immutable model-ID diagnostic snapshot, clears its model map plus
  RuntimeQueue/Scheduler ownership, and detaches every model's queued-delivery
  services, recovery timer, pending state, and observers before attempting
  cancellation. `RuntimeModelGraph.close()` always invokes that registry close
  after dependent projection unsubscribe, even when either layer fails.
  Separately held models remain ordinary detached values for inspection and
  mutation, while a caller-held closed graph/registry retains no model or
  callback owner.
- Python `RuntimeCommandGraph.close()` now snapshots its tracked keymap and
  alias cleanup set, clears both handle lists and the complete
  `RuntimeCommandServices` bundle before invoking external removals, and keeps
  the existing exhaustive ordered error reporting. Closed graph service access
  fails clearly, while immutable command-order diagnostics remain available.
  A held closed graph therefore no longer retains CommandRegistry, Keymap,
  widget forest, tag types, or diagnostic callback owners.
- Python `Binding.detach()` now releases the complete leaf runtime graph:
  provider/model/widget context, RuntimeQueue/Clock/Scope/Scheduler services,
  transform executor/error callbacks, resolved endpoints and transform chain,
  pending samples, and cached model values. A clearable callback lease keeps a
  direct binding alive through active subscriptions without making stale
  callbacks retain it after detach. Queue/timer/subscription callbacks use that
  lease or weak ownership, recursive detach is guarded, and release is deferred
  only until a callback that initiated detach finishes its current snapshotted
  delivery. Immutable declaration/address/counter/error and endpoint-reference
  diagnostics remain available.
- `f6509f9` exposed Python declarative custom widget/provider registries,
  provider factory services, and `RuntimeSessionConfig`.
- `e13e2a1` exposed Python declarative widget service injection and managed
  composer external editing.
- `4da851b` aligned Python declarative shutdown with the application lifecycle:
  providers stop before command/focus/tree teardown and synchronous child-first
  disposal.
- `d53cdc7` completed Python declarative managed-suspension integration,
  including widget/focus pause and restoration, capability/title reacquisition,
  injected activity, and native POSIX/Windows defaults.
- `4344906` wired the existing staged interrupt policy through Python's
  declarative runtime host, including foreground cancellation, idle escalation,
  modal confirmation, orderly shutdown, and the agent profile fallback chord.
- `e0e396f` moved Python TextView stream-model shorthand into the ordinary
  BindingEngine. Its private projection endpoint owns initial synchronization,
  bounded queued delivery, incremental retained-line updates, authoritative
  rebuild, error accounting, and graph-close detachment.
- `8085ffa` closed the remaining declarative widget-endpoint gap in Python.
  Stack, Dock, Overlay, ScrollView, and Table composite fields now have the same
  bounded live adapters as the native host, including two-way string/object
  table-filter projection.
- `8bf0f69` moved interactive `avui run` directly onto
  `DeclarativeRuntimeHost`; the old `avui-run` subprocess bridge and runner-
  discovery code are gone.
- `e13081f` added the complete Python declarative host: native platform backend,
  lifecycle, View/tree ownership, style/layout/frame pipeline, input routing,
  providers, bindings, commands, keymaps, focus, suspension, and restoration.
- `137189d`, `ccb120b`, `145a73a`, and `8dc3842` construct the live provider,
  named-transform, binding, command-alias, and keymap graphs from the stage-10
  plan. Earlier model/widget graph construction remains inert until this host
  activates it.
- A real 80x24 POSIX PTY smoke test rendered the declared static-provider value
  before the first frame, routed F10 through the input stack, exited with status
  0, and emitted cursor restoration. This exercises the Python CLI path, not a
  headless substitute.
- Current full gates: historical native **1409/1409 CTest** (no C++ files in
  this slice); **1574 Python tests passed with 18 expected platform skips**;
  Ruff clean over `python`; strict mypy clean over **179 package files**; clean
  diff checks.
- CI/workflow changes remain explicitly out of scope. The known Python leaf-
  binding ownership gap is closed. Next, audit the source and progress matrix
  for another concrete non-gated implementation gap;
  migration/reload/record/replay, persistence/export, control/approval, ABI/
  bindings, observability, and crash-report formats remain gated by missing
  normative chapters 10–15.

M4j-5 adds bounded pure-data `avui.theme/v1` YAML/JSON loading, runtime-owned
theme-file watching with off-writer validation and atomic queue-side apply,
failure-preserving recovery, and the stable `--theme NAME|PATH` native/Python
runner override, completing AVUI-CFG-022 and the live-reload half of
AVUI-STY-007 (**M4 ACTIVE**).
M4k-1 begins the native AVUI/Python core with signed-cell geometry, immutable
style/Cell/DisplayList records, a wide-footprint-safe Canvas, bounded damage
coalescing, absolute-position diff/apply equivalence, the complete immutable
`avui.caps/v1` data shape, normalized scripted-event and virtual-clock
foundations, and a transactional deterministic headless Backend. Every
existing C++ display-list golden round-trips byte-for-byte through Python
(AVUI-DOM-003, AVUI-BCK-004/006/008/013, AVUI-REN-002/003/010…012; **M4
ACTIVE**).
M4k-2 completes the native Python text/render foundation with exact Unicode
15.1 extended-grapheme segmentation, deterministic display width, strict and
incremental UTF-8 decoding, hostile-control/ANSI sanitization with designated
SGR styling, explicit byte/code-point/grapheme/cell position domains, and the
bounded clip/count-or-strict Painter. Python consumes an exact-pinned UCD and
passes all 1,187 shared Unicode grapheme-break vectors (AVUI-TXT-001…006,
AVUI-REN-004; **M4 ACTIVE**).
M4k-3 completes the native Python ten-stage frame pipeline over the bounded
Painter and Backend contracts: idle/FPS gating, queued structural boundaries,
resize epochs, damage, standalone measure/arrange, paint, transparent/modal
overlay composition, cursor/title arbitration, diff, exactly one commit,
recoverable retry, immutable metrics, and committed-frame observation. Its
representative frame stream is byte-identical to the C++ golden
(AVUI-REN-005/007…014, AVUI-LAY-007; **M4 ACTIVE**).
M4k-4 completes the native Python runtime substrate: the five-lane bounded
priority/coalescing queue, structured cancellation-scope ownership,
monotonic scheduler with debounce/throttle policies, ordered eight-state
Application lifecycle, and asyncio-native single-writer RuntimeSession. The
session owns backend acquisition/mode negotiation, first-frame gating,
normalized input admission, computed waiting, failure containment, and
terminal restoration; the synchronous wrapper is available only outside an
already-running event loop (AVUI-RUN-003/004/007/025…039,
AVUI-BCK-001/002/004; **M4 ACTIVE**).
M4k-5 completes the Python-first POSIX stdlib-curses Backend: inert/single-
owner acquisition, exact mode and signal restoration, defensive terminfo/
environment/profile discovery, bounded one-flush transactions, indexed-color
LRU invalidation, normalized text/key/paste/mouse/resize/EOF input, a
signal-safe SIGWINCH self-pipe with settle gating, and event-loop-native FD
waiting. Real PTY coverage verifies output, resize, and exact tty restoration
(AVUI-BCK-001/002/004…013, AVUI-EVT-004/005; **M4 ACTIVE**).
M4k-6 completes the native Python shared tag foundation: normalized typed tags
and provenance, the closed bounded predicate compiler reused by query/style/
event surfaces, immutable matchers and combined event selectors, plus the
incremental generation-bound exact/namespace/ID/type index with deterministic
mounted-forest order and costed query plans. Python consumes the same tag and
selector corpora as C++ (AVUI-TAG-001…015, AVUI-DOM-008; **M4 ACTIVE**).
M4k-7 completes the native Python semantic style/theme layer over that shared
predicate core: tokens and patches, bounded descendant selectors, canonical
compiled themes, non-color indicators and capability-selected glyphs, the
fixed cascade, CIE76 color degradation, identity-safe resolution caching, and
atomic theme-epoch invalidation through pipeline stage 2 and curses pair-cache
reset. Python now consumes the shared selector-consumer corpus as well
(AVUI-STY-001…007; **M4 ACTIVE**).
M4k-8 completes the native Python integer-only layout layer: canonical bounded
units, box/collapse and overflow decisions, exact deterministic distribution,
layout nodes and final-pass inspection, the bounded fixed-point/oscillation
engine, all nine Stack/Dock/Overlay/Scroll/Flex/Grid/Frame/ViewStack/SplitPane
policies, and frame-pipeline settle/fallback wiring. Python now covers the full
AVUI-LAY-001…011 contract before widget construction begins (**M4 ACTIVE**).
M4k-9a adds the native Python typed reactive-property layer: declaration-owned
conversion/normalization/equality, exact invalidation classes, ordered bounded
observers with cycle/depth diagnostics and rollback, nested transaction
batching, declarative/runtime erased assignment, defensive JSON inspection,
and lifetime-safe coordinator registration (AVUI-STA-003/005/006; **M4
ACTIVE**).
M4k-9b completes the native Python common widget foundation: stable identity,
tags and orthogonal/interaction state, the paintable/taggable plus dedicated
layout-node dual interface, complete queued lifecycle and owned tree mutation,
pipeline/style/tag/focus/event integration, inspection and persistence
declarations, all seven data presentation states, and the typed stable-name
registry/decorator with bounded metadata and inert unknown-name behavior
(AVUI-WID-001…010/032/035; **M4 ACTIVE**).
M4k-10 begins the native Python baseline catalog with the complete Label/Text
control and real Stack, Dock, Overlay, and ScrollView widget wrappers. It adds
grapheme/cell-safe fitting, queue-mediated bounded marquee with reduced-motion
fallback, clipped child painting, retained/clamped scrolling, the WidgetTree
scheduler seam, and exact schema-backed registration metadata for all five
implemented types (AVUI-WID-012, AVUI-LAY-002/011, AVUI-REN-004; **M4
ACTIVE**).
M4k-11 adds the complete registered-name Python TransformRegistry and all 14
built-ins, then uses it for the native ProgressBar. ProgressBar now has atomic
finite range semantics, registered formatting, exact determinate/indeterminate
rendering and accessibility, presentation-state integration, and a
queue-mediated reduced-motion-aware scheduler animation. The baseline registry
now exposes six real widget types (registered-transform portion of
AVUI-DAT-035; AVUI-WID-016; **M4 ACTIVE**).
M4k-12a begins the dependency-complete Python interaction port with the shared
application EventEmitter, canonical normalized key/chord identity, layered
Keymap, and semantic CommandRegistry. Typed arguments, declarative aliases,
enablement-only queries, handler precedence, redacted lifecycle records,
observers, and correlated asynchronous completion/cancellation now match the
C++ M2d contracts (AVUI-EVT-001/004/005/009; AVUI-CMD-001…004; **M4 ACTIVE**).
M4k-12b adds the application-central Python FocusManager: the six-term
eligibility tuple, deterministic traversal/relocation, ordered cancellable
focus events, derived focus-within state, nested history scopes, modal trap
FSM, spatial navigation, view-stack suspension, explicit widget-unmount
cleanup, and bounded oscillation are complete (AVUI-FOC-001…008; **M4
ACTIVE**).
M4k-12c completes the native Python M2d interaction stack with shared
EventNode hit testing and the two-phase EventRouter. Capture/target/bubble,
keymap/default/unhandled resolution, emergency keys, command and keyboard/
pointer activation convergence, pointer capture/hover, modal outside presses,
privacy-aware journaling, exception/depth containment, and concrete WidgetTree
service/lifecycle wiring are complete (AVUI-EVT-006…012; **M4 ACTIVE**).
M4k-13 adds the native Python Button over that shared stack. Its seven typed
properties, mnemonic/themed rendering, `widget.activate` convergence, exact
JSON command dispatch, correlated asynchronous busy state and warning timer,
optional queue-mediated modal confirmation, teardown, accessibility,
inspection, and schema-backed focusable registration now match the C++
baseline (AVUI-WID-013/014; **M4 ACTIVE**).
M4k-14 completes the native Python TextInput and its runtime-only registered-
name validator/clipboard seams. Grapheme-domain editing and selection, eight
semantic commands, controlled mode, bounded/sanitized insertion, validation,
password non-disclosure, cursor/scroll/rendering, persistence rules,
accessibility, inspection, focus/input routing, teardown, and schema-backed
registration now match the C++ baseline (AVUI-WID-015; **M4 ACTIVE**).
M4k-15 completes the shared native Python bounded multiline text substrate.
Stable line identities/revisions, cumulative retention/decode/truncation
accounting, incremental UTF-8 and terminal-escape filtering, grapheme-domain
multiline replacement, and revision-keyed none/character/word wrap caching now
match the C++ foundation without a quadratic large-line append path
(AVUI-WID-015, AVUI-TXT-005/006; **M4 ACTIVE**).
M4k-16 completes native Python TextView with stable virtual scrolling/follow,
bounded search/highlights, logical selection/copy, safe SGR opt-in painting,
commands, accessibility, export, and lifecycle cleanup (AVUI-WID-015;
**M4 ACTIVE**).
M4k-17 completes native Python TextArea with grapheme-safe multiline mutation,
visual navigation, focused cursor ownership, selection/cut/paste, bounded
search/highlights, commands, accessibility, and buffer-retention reconciliation
(AVUI-WID-015; **M4 ACTIVE**).
M4k-18 adds the native observable/addressable scalar, object, keyed-list, and
host-pruned selection model foundation, atomic stable-key merge algebra,
deterministic 32-bit virtualization/anchor/selection primitives, and the shared
registered item-renderer WidgetTree service. It also closes the corresponding
C++ direct-replacement duplicate-key invariant (AVUI-DAT-024/030/031,
AVUI-WID-028…031; **M4 ACTIVE**).
M4k-19 completes the native Python ListView with keyed filtering/sorting,
cursor/selection/scroll identity, bounded regular-expression matching,
O(visible) rendering, semantic interaction, accessibility, inspection, export,
and lifecycle cleanup. C++ now preserves cursor identity through filtering too,
and its keyed-list index removes quadratic large-model construction
(AVUI-WID-017/021/028…031, AVUI-DAT-031; **M4 ACTIVE**).
M4k-20 adds the native bounded `RecordBuffer`, all four retention policies,
monotonic sequence identity and accounting, immutable read views, typed
`ColumnMeta`, and the observable bounded `TableModel` with stable atomic merge
semantics. Native Table now has its real data substrate rather than a widget-
local row store (AVUI-DAT-024…026/030/031; **M4 ACTIVE**).
M4k-21 completes the native Python Table with typed columns, sampled/sticky
width resolution, pinned horizontal layout, stable asynchronous multi-sort,
bounded global/per-column filtering, sequence-backed malformed-row identity,
two-dimensional row/cell interaction, viewport-only rendering, localized
formatting failure, commands, accessibility, inspection, export, and lifecycle
cleanup. The baseline registry now contains all twelve native widget/container
types. C++ Table now also preserves logical cursor identity while filtering
(AVUI-WID-018…021/028…031; **M4 ACTIVE**).
M4k-22 closes the native Python baseline integration proof: all twelve
registry factories now construct, mount, lay out, paint, commit, unmount, and
dispose together through one exact headless golden, while a cross-layer
WidgetTree overlay case proves modal composition, topmost hit testing,
cursor/title precedence, restoration, and lifecycle cleanup (AVUI-WID-002,
AVUI-REN-007…013, AVUI-EVT-010; **M4 ACTIVE**).
M4k-23 adds the native Python provider data-runtime foundation: exact immutable
`avui.sample/v1` envelopes, the complete eight-state lifecycle, application-
scoped manager/fan-out, monotonic pull/retry/slow-probe/staleness scheduling,
pure freshness projection, and real static/callable/timer/test providers in a
closed registry. C++ staleness now uses the same normative strict boundary
(AVUI-DAT-001…011/017/038/039; **M4 ACTIVE**).
M4k-24 completes the native Python parser matrix: all eleven total parsers,
the shared 41-case C++/Python corpus, a deterministic step-bounded regex VM,
incremental configured decoding, cross-chunk ANSI/OSC/control containment,
tab handling, input bounds, exact-JSON enforcement, and schema-aligned options.
The audit also hardens both regex engines against stacked quantifiers and fixes
whitespace-class ordering (AVUI-DAT-021…023; **M4 ACTIVE**).
M4k-25 adds native Python managed POSIX process execution: argv/cmd/explicit-
shell declarations, owned process groups, bounded incremental stdout, all four
stderr dispositions, typed exit/failure records, timeout/cancellation with the
declared grace sequence, a bounded worker pool, sandbox-hook integration, and
deterministic key/explicit-value/cross-chunk redaction (AVUI-DAT-012…015/020/
040; **M4 ACTIVE**).
M4k-26 adds the native point-of-use secret contract and resolved command layer:
bounded per-run lookup/cache and value-free errors, non-recursive argv/cwd/env
templates, exact-one-element parameter insertion, explicit-shell quoting,
sandbox wrapping, pre-parser redaction, total `PollResult` projection, and a
bounded worker owning the whole lookup→execution→parse path (AVUI-CFG-019/020,
AVUI-DAT-012/015/016/020/021/040; **M4 ACTIVE**).
M4k-27 completes the native pull `CommandProvider`: inert construction,
manager-owned lifecycle, monotonic scheduling/retry/probes, every bounded
overlap policy and counter, exact rebind cancellation/immediate rerun, lane-2
completion delivery, generation-safe stop/restart, and real process/parser/
secret/sandbox/log integration (AVUI-DAT-016/017/019/020; **M4 ACTIVE**).
M4k-28 completes the native push/append `CommandStreamProvider`: point-of-use
resolution and incremental parsing stay on a bounded worker, stdout is never
retained, records flush at 512 or 50 ms, all four bounded-buffer policies are
implemented with source-pausing `block`, and generation-safe lane-2 delivery,
retry, rebind, cancellation, counters, and registry construction are complete.
`command` and `command-stream` are now registered under their stable names
(command-stream portion of AVUI-DAT-010/013/016/017/022/023/025/027/040;
**M4 ACTIVE**).
M4k-29 completes native bounded file read/tail: whole-file snapshots and
incremental follow sweeps run off the writer; tail state spans byte chunks and
sweeps, detects inode/device replacement and size shrink, uses bounded parser/
record-buffer windows with exact backpressure, resolves/redacts secret-backed
paths per operation, and self-heals through retry/slow probes. `file` is now a
complete stable registry type (file portion of AVUI-DAT-010/013/017/021…023/
025/040; **M4 ACTIVE**).
M4k-30 adds native parity for the currently closed Linux `system` surface:
bounded `loadavg` and total-parser-backed `meminfo` snapshots, typed malformed
input containment, retry/self-healing through the ordinary pull lifecycle, and
a stable registry factory. The broader cross-platform counter record shape is
still not pinned by the draft (system portion of AVUI-DAT-010/017/021…023;
**M4 ACTIVE**).
M4k-31 completes lifecycle-scoped typed channels and the bounded native
`channel` provider; M4k-32 completes push/pull latest-all/latest-any combined
providers and the ten-name core provider matrix; M4k-33 adds the bounded
per-binding queue with every declared update/overflow mode; M4k-34 publishes
the canonical `avui.binding/v1` declaration/reference/error contract and the
explicit bindable-widget property adapter registry; M4k-35 adds executable
bounded restricted-expression transforms plus side-effect-free live provider/
model/widget resolution and validation; M4k-36 installs the scoped one-way
runtime, bounded lane-2 pump, complete null/error/validation pipeline, and
bounded diagnostics; M4k-37 completes monotonic provider freshness projection,
binding-window precedence, exact stale timers, and recovery; M4k-38 adds the
application-owned binding engine, canonical addresses, atomic scoped graph
mutation, resolved dependency-cycle diagnostics, and transitive provider
reverse lookup; M4k-39 completes echo-safe one-way-to-source and two-way
delivery across model and widget endpoints, including path-aware cycle and
notification handling. The native Python binding runtime now implements all
three declared directions
(AVUI-EVT-013, AVUI-DAT-010/028/032…039;
**M4 ACTIVE**).
M4k-40 closes the native Python runtime half of the staged form-control
surface. Checkbox and Toggle now share atomic command-backed boolean
activation while retaining distinct types, roles, glyph indicators, and
accessibility semantics; RadioGroup owns its bounded exclusive selection
model and converges arrow, Space, pointer, and programmatic interaction through
one rollback-safe command path. All three expose schema-backed configuration,
live property-binding adapters, persistence metadata, lifecycle cleanup, and
real headless-pipeline rendering. Their staged factory set remains separate
from the unchanged twelve-type baseline registry (AVUI-WID-023; **M4/M5
ACTIVE**).
M4k-41a adds the dependency-complete native Python `TreeModel`: exact stable
scalar keys, bounded indexed storage, atomic child batches, insertion-stable
roots/siblings, cycle-safe subtree moves, subtree removal, isolated
inspection JSON, and one-notification mutation semantics now match the C++
TreeView substrate. Invalid Python mutations raise `ModelError` while
state-absent lookup/removal remains total (AVUI-WID-022/028…031; **M4/M5
ACTIVE**).
M4k-41b completes native Python `TreeView` over that substrate: iterative
stable-key projection, hierarchy navigation and multiselection, lazy branch
load/error/retry isolation, capability-degraded connectors, viewport-only
paint/accessibility, persistence metadata, semantic commands/input, lifecycle
cleanup, live configuration/binding properties, and a separate staged factory
now match the published C++ runtime without changing the twelve-type baseline
(AVUI-WID-022/028…031; **M4/M5 ACTIVE**).
M4k-42a ports the shared native Python `Select`, `Menu`, and
`CommandPalette` runtime over the existing keyed-list, overlay, modal-focus,
scheduler, event, and command services. Stable selection/cursor identity,
bounded filtering/typeahead/submenus, predicate-only enablement, converged
keyboard/pointer/outside-dismiss paths, failure-preserving invocation,
queue-saturation recovery, paint, and accessibility are implemented and
focused-tested. Separate staged registry/config/binding and real-pipeline
integration remain in the immediate M4k-42b follow-up (AVUI-WID-024/036;
**M4/M5 ACTIVE**).
M4k-42b completes that staged integration with a separate atomic three-name
factory/registration group, generated-schema metadata, live property-binding
proof, and a real headless pipeline overlay golden. The twelve-name baseline
registry remains unchanged. Warning-clean build, all 1127 CTest registrations,
all 952 Python tests, repository Ruff, strict mypy over 132 package files,
schema drift, focused formatting, boundary/unfinished-code scans, randomized
focused runs, and diff checks are green (AVUI-WID-024/036; **M4/M5 ACTIVE**).
M4k-43a ports native Python `Dialog` over the shared owner-bound overlay,
focus, event, command, layout, and render services. Modal/modeless scope
semantics, focus-history fallback, bounded text/widget bodies, semantic action
roles, resize/scroll behavior, deferred mutation recovery, inspection, and
accessibility now match the C++ M5b-4 runtime. M4k-43b adds the concrete
bounded FIFO `DialogConfirmationService` consumed by `Button.confirm`, plus a
separate schema-backed staged factory/config/binding/headless-pipeline path
without changing the twelve-name baseline (AVUI-WID-014/025; **M4/M5
ACTIVE**).
M4k-44 completes native Python `StatusBar` and `NotificationCenter`. Ordered
status fields now render all data-presentation states and refresh their
transitively bound providers through typed `WidgetTree` binding/provider
services. Notifications use bounded focus-neutral owner overlays, exact timed/
persistent/muted/overflow/decision-rejection policy, polite/assertive
accessibility, acknowledgement events, bounded history, and a real modal
Dialog history surface. A separate two-name schema-backed factory set proves
configuration, live binding, saturation rollback, and production headless-
pipeline rendering without changing the twelve-name baseline (AVUI-WID-007/
027; **M4/M5 ACTIVE**).
M4k-45 completes native Python `CanvasWidget` and its typed renderer registry.
Named declarative renderers resolve only from an injected stable-name service;
in-code callbacks remain runtime-only. Both receive an immutable size/style/
part-style context and a local bounded Painter, with strict faults, production
drop accounting, origin/style/accessibility metadata, explicit missing-name
diagnostics, presentation and inspection state, and lifecycle cleanup. A
separate schema-backed factory/config/binding/headless-pipeline path leaves the
twelve-name baseline unchanged (AVUI-REN-004, AVUI-WID-026/032/034/035;
**M4/M5 ACTIVE**).
M4k-46 closes the remaining Python custom-widget registry/catalog seam. An
exact live `WidgetRegistry` now projects directly into the inert declarative
catalog without invoking factories, preserving schema documents, child/focus/
slot metadata, exact membership, and profile-independent custom names. The
idiomatic decorator path is proven through inert validation/default planning
and explicit config-aware materialization; null schema documents remain valid
only for in-code registration and fail declarative planning (AVUI-WID-032/035;
**M4/M5 ACTIVE**).
M4k-47 adds native Python Flex/Grid wrappers over the complete deterministic
policies with bounded reactive configuration, direct typed setters, clipped
child painting, separate staged factories, live binding, and exact headless-
pipeline integration (AVUI-LAY-011; **M4/M5 ACTIVE**).
M4k-48 adds the native themed Frame/panel wrapper with the exact-one-child
declarative shape, live bounded decoration/padding, semantic style parts,
capability-selected border glyphs, collapsed shell/dot presentation, and a
separate staged live/headless path (AVUI-LAY-011; **M4/M5 ACTIVE**).
M4k-49 adds native Python Tabs/ViewStack with bounded reactive activation,
mounted hidden inactive pages, zero inactive geometry, per-page focus history,
retained scroll/selection state, separate staged factory/config/binding
integration, and an atomic two-frame headless transition (AVUI-LAY-011;
**M4/M5 ACTIVE**).
M4k-50 completes the published native Python staged container set with
SplitPane: bounded live axis/weight/minimum configuration drives the complete
integer policy, resize ratios are persisted and observable, themed dividers
own captured pointer dragging and teardown, and a separate staged factory/
binding/two-frame headless path matches C++ behavior (AVUI-LAY-011; **M4/M5
ACTIVE**).
M4k-51 closes the Python control-object address foundation with the exact
Schema 3.1 one-pass UTF-8 codec, canonical comparison form, typed failures,
and every Table 3.10 chain. The shared C++ decoder now also rejects encoded
spellings of decoded reserved IDs without inferring double encoding
(AVUI-CTL-003/004/007; **M4/M5 ACTIVE**).
M4k-52 ports Application-scoped named live/frozen selections to Python with
single-registry ownership, stable/canonical member identity, exact lazy
generation/revision semantics, frozen dangling accounting, deterministic
ranks/reasons, and exact `avui.selection/v1` inspection (AVUI-TAG-016…018;
**M4/M5 ACTIVE**).
M4k-53 adds Python's uniform query/selection group-operation engine with
stable document-order snapshots, exact structured per-target accounting,
failure isolation, dangling/address safeguards, and total visibility/
enablement rows through ordinary focus-safe widget mutation (AVUI-TAG-019;
**M4/M5 ACTIVE**).
M4k-54 completes Python heterogeneous batch property assignment over that
engine: every target uses its own reactive declaration, missing declarations
skip, typed/normalized/observer failures are atomic and isolated, unchanged
values remain applied, and runtime assignment does not require declarative
config eligibility (AVUI-TAG-020; **M4/M5 ACTIVE**).
M4k-55 ports focus-first-eligible to Python with stable document-order choice,
the central active-scope eligibility predicate, cancellable focus delivery,
complete result accounting, focus preservation on failure/no match, and the
required no-eligible diagnostic (AVUI-TAG-021; **M4/M5 ACTIVE**).
M4k-56 adds Python apply/remove style-class group operations with whole-request
normalized tag validation, `code` provenance, authority-scoped removal,
idempotent exact accounting, transactional TagIndex changes, and immediate
StyleEngine re-resolution (style-class portion of AVUI-TAG-023; **M4/M5
ACTIVE**).
M4k-57 ports local group command invocation to Python with request-wide exact-
JSON/command preflight, stable target/view/scope/member context, nonexecuting
enablement-aware skips, async acceptance, exception containment, and exact
per-target outcome mapping (local-authority portion of AVUI-TAG-022; **M4/M5
ACTIVE**).
M4k-58 ports local group provider refresh to Python with direction/path-aware
transitive reverse-binding lookup, lifecycle/overlap-preserving manager calls,
once-per-request provider deduplication, deterministic multi-provider status
aggregation, and exception isolation (Table 9.8 refresh-providers row /
AVUI-TAG-019; **M4/M5 ACTIVE**).
M4k-59 closes Python shared selector-consumer parity with one committed
12-case corpus driven through direct matching, live indexed diagnostics/
devtools, style selectors, and event channels, including shared warning/error
diagnostics and stable document order. The legacy mapping audit found no
forbidden shim; migration fixtures and telemetry remain gated on missing files
15 and 10/13 respectively (AVUI-TAG-024/025; AVUI-TAG-026 gated; **M4/M5
ACTIVE**).
M4k-60 begins the final staged Python backend gap with a backend-neutral,
bounded raw VT input normalizer matching the native control/CSI/SS3/Kitty,
ESC-disambiguation, bracketed-paste, SGR/X10 mouse, hostile-byte, and EOF
contracts. Native POSIX/Windows transports, discovery/probes, and Windows tier
selection were the remaining work at that checkpoint; M4k-61/M4k-62 below
complete the direct engine and its POSIX realization.
M4k-61 adds the exported transport-independent Python direct ANSI/VT Backend:
inert construction, fixed-order acquisition/restoration, bounded differential
transactions, safe OSC/style/cursor encoding, input-mode negotiation, shared
raw-input normalization, resize settling, and typed failure/full-damage
semantics. M4k-62 below completes its native POSIX realization; Windows tier
selection remains active under AVUI-BCK-014 (**M4 ACTIVE**).
M4k-62 adds the production Python POSIX direct-terminal transport plus shared
layered discovery, bounded active probes, secure per-TERM caching, exact raw-
mode restoration, duplicate-terminal exclusion, signal-safe SIGWINCH self-
pipe delivery, poll/asyncio-native wake, and real-PTY end-to-end conformance.
M4k-63 adds the platform-neutral Python Windows Console input translator with
the native key/function/modifier, UTF-16/AltGr, mouse/focus/resize, repeat,
and bounded-drop semantics. M4k-64 adds the native Win32 Console acquisition/
preferred VT adapter and strict typed VT-to-legacy selector. M4k-66 below adds
the semantic legacy tier and connects the production tiered factory. M4k-67
completes scenario-scoped hosted ConPTY and closes the implementation portion
of AVUI-BCK-014; native-Windows CI proof remains under AVUI-PORT-001
(**M4 ACTIVE**).
M4k-65 adds the requirement-complete implementation progress matrix and a
runnable consumer gallery: six trusted command-driven declarative dashboards
cover six command sources and five staged layout policies, while four Python
and two compiled C++ programs exercise the public headless, provider, command,
tag, and embedded-declarative APIs. Native CTest and Python subprocess/schema
tests keep the gallery current. A clean-process import exposed and fixed a
Python `avui.commands`/input/runtime type-only circular dependency. The next
implementation slice was the semantic Python legacy Windows Console tier.
M4k-66 completes that direct-backend work, M4k-67 completes hosted ConPTY, and
M4k-68 completes Python Windows Job Object command execution. M4k-69 completes
AVUI-RUN-006 in both realizations with reusable backend reacquisition,
commit-or-clear managed suspension, queue/timer gating, sync/async external
activity, capability/size rediscovery, widget/focus/theme restoration, forced
full repair, and the declarative `app.suspend` / Ctrl+Z path. M4k-70 closes
AVUI-DAT-036 in both realizations with trusted transform placement, lazy
bounded managed workers, ordered lane-2 completion, error-policy routing, and
exact worker accounting (**M4 ACTIVE**).
M5a-1 begins the staged surface with Application-scoped named live/frozen
selection sets, exact `avui.selection/v1` serialization, generation/revision
tracking, dangling detection, document ranks, and deterministic membership
reasons (AVUI-TAG-016…018; **M5 ACTIVE alongside the remaining gated M4
surface**).
M5a-2 adds the uniform local group-operation foundation over query and
selection targets, structured per-target accounting, failure isolation,
dangling skips, and total visibility/enablement operations with focus-safe
relocation (AVUI-TAG-019; **M5 ACTIVE**).
M5a-3 completes heterogeneous batch property assignment over that engine,
including declaration-driven type conversion and normalization, target-local
atomicity, missing-property skips, fault isolation, and runtime assignment
that remains distinct from declarative config eligibility (AVUI-TAG-020;
**M5 ACTIVE**).
M5a-4 completes focus-first-eligible for query and selection targets using
the central active-scope eligibility predicate, document order, cancellable
focus delivery, complete target accounting, and the required no-match
diagnostic (AVUI-TAG-021; **M5 ACTIVE**).
M5a-5 completes the independently specified apply/remove style-class group
rows with request-wide tag validation, `code` provenance, authority-scoped
removal, transactional index updates, idempotence, and live style
re-resolution (style-class portion of AVUI-TAG-023; **M5 ACTIVE**).
M5a-6 completes local-application group command invocation with handler-free
request preflight, stable per-member handler context, enablement-aware
skips, async acceptance, and target-local failure isolation (local-authority
portion of AVUI-TAG-022; **M5 ACTIVE**).
M5a-7 completes local-application group provider refresh with a lifecycle-
aware manual-refresh contract, command-provider overlap reuse, direction- and
path-aware reverse binding traversal, shared-provider deduplication, and exact
per-member accounting (Table 9.8 refresh-providers row / AVUI-TAG-019;
**M5 ACTIVE**).
M5a-8 completes shared tag-selector consumer parity across styling, event
channels, indexed diagnostics/devtools queries, and direct test queries; it
also closes the implementable legacy-mapping audit and records the exact
missing-file gates on tag telemetry (AVUI-TAG-024/025; AVUI-TAG-026 gated;
**M5 ACTIVE**).
M5b-1 completes the staged Checkbox, RadioGroup, and Toggle controls with
semantic checked state, group-owned radio selection, converged keyboard/
pointer commands, pre-commit bound-command rollback, distinct monochrome
states, accessibility and persistence metadata, and C++/Python declarative
catalog/profile parity (AVUI-WID-023; **M5 ACTIVE**).
M5b-2 completes TreeView with an indexed bounded tree model, stable-key
visible-node projection, expand/collapse and parent/child navigation, scoped
lazy branch loading/error/retry, viewport-bounded rendering, accessibility,
persistence declarations, and C++/Python declarative/runtime parity
(AVUI-WID-022/028…031; **M5 ACTIVE**).
M5b-3 completes Select, Menu, and CommandPalette over the shared keyed-list,
overlay, focus-trap, and command infrastructure, including bounded nested menu
composition, predicate-only command enablement, converged keyboard/pointer/
outside-dismiss interaction, accessibility, and C++/Python declarative/runtime
parity (AVUI-WID-024/036; **M5 ACTIVE**).
M5b-4 completes Dialog as a real owner-bound modal/modeless overlay with
bounded text or widget bodies, command-backed action roles, focus trapping and
safe restoration, resize/body-scroll behavior, accessibility, and C++/Python
declarative/runtime parity. It also supplies the default concrete Button
confirmation service through the same Dialog path (AVUI-WID-014/025; **M5
ACTIVE**).
M5b-5 completes StatusBar and NotificationCenter with bounded ordered status
fields, provider refresh, nonmodal owner-bound notification overlays, timed
expiry, overflow/history policy, explicit non-stealing focus behavior, and
C++/Python declarative/runtime parity (AVUI-WID-007/027; **M5 ACTIVE**).
M5b-6 completes the locally specified Canvas/custom-renderer substrate and
strict Painter auditing: named declarative renderers and in-code callbacks
paint only through local bounded painters, production clips/counts, strict
mode raises typed paint faults, renderer declarations carry style,
accessibility, and origin metadata, and C++/Python catalog/profile metadata is
in parity (AVUI-REN-004, AVUI-WID-026/032/034/035; **M5 ACTIVE**).
M5b-7 closes the executable custom-widget registration path: complete bounded
registration metadata is enforced, exact registry snapshots feed inert
declarative stages 6–10 without factory execution, registered custom schemas,
defaults, focus metadata, and live factories work end-to-end, and the inert
Python catalog has matching behavior (AVUI-WID-032/035; **M5 ACTIVE**).
M5b-8 completes qualified-name custom-widget worker delegation: the
application owns a lazy bounded facility, C++ admits only registered free
functions and Python only identity-verified importable module functions, exact
bounded JSON crosses the seam, results return through runtime lane 2, and
cancellation, saturation, failure, shutdown, and inspection behavior match
(AVUI-WID-034; **M5 ACTIVE**).
M5b-9 closes the retained Widget painter-boundary gap: extension callbacks are
restricted to exact content rects, descendants intersect every ancestor
content rect unless the explicit overflow policy is disabled, widget-local
bounds remain hard in all cases, nested drops reach frame metrics, and strict
mode rejects ancestor-chain violations in both runtimes (AVUI-REN-004; **M5
ACTIVE**).
M5b-10 closes the collapsed-widget diagnostic gap: layout sinks carry the
exact geometry epoch, runtime delivery is direct rather than routed,
`widget.collapsed` includes widget identity plus epoch, same-epoch repaints are
deduplicated, and widget inspection exposes the `too_small` projection in both
runtimes (AVUI-LAY-006; **M5 ACTIVE**).
M5b-11 closes the total-transform boundary: registered and expression inputs,
arguments, and outputs are finite bounded exact JSON; the shared grammar
preserves the complete int64/uint64 literal domain and rejects malformed or
out-of-range numbers; cached native binding transforms retain the checked
boundary; and every failure reaches binding policy with its exact transform
name/index (AVUI-DAT-035/036; **M5 ACTIVE**).
M5b-12 closes the normalized-event boundary: the exact 12-field envelope,
fixed taxonomy, canonical modifiers, addresses/phases/integer domains, and
finite depth-64/node-100,000 exact JSON payloads are enforced in both
runtimes; typed errors fail at emission/deserialization, framework emitters
cannot claim `user.*`, and router/channel/headless ingress revalidates mutated
records against one shared conformance corpus (AVUI-EVT-001/002/003; **M5
ACTIVE**).
M5b-13 corrects an overclaimed provider row: Table 7.7's `system` provider now
has typed bounded Linux CPU, memory, process, filesystem, and network snapshots
in both runtimes, alongside the compatible loadavg/meminfo views. Native macOS
and Windows collectors remain, so AVUI-DAT-010 and AVUI-PORT-001 are honestly
Partial rather than Done (**M3 ACTIVE**).
M5c-1 replaces the staged Flex/Grid layout stubs with complete deterministic
policies and real container widgets, including alignment, weighted growth and
shrink, explicit/implicit grid tracks and spans, inspection, live bindings,
declarative construction, C++/Python schema/catalog/profile parity, and a
headless display-list golden (AVUI-LAY-011; **M5 ACTIVE**).
M5c-2 completes the Frame container as the canonical frame/panel surface:
box-model border/title/footer/padding decoration around exactly one
declarative content child, with reactive properties, theme-selected glyphs,
collapsed-frame presentation, runtime bindings, schema/catalog/profile
parity, and headless display-list coverage. The shared C++ schema-fragment
validator now also enforces JSON Schema string/array/object size limits with
Unicode-scalar string lengths (AVUI-LAY-011; **M5 ACTIVE**).
M5c-3 completes Tabs/ViewStack through the canonical `tabs` container: one
bounded active page receives the full extent while inactive pages remain
mounted but hidden, zero-arranged, unfocusable, unpainted, and unhittable;
page-keyed focus history plus retained widget-local scroll/selection state,
reactive switching, C++/Python declarative parity, and an atomic-switch
headless golden cover the full contract (AVUI-LAY-011; **M5 ACTIVE**).
M5c-4 completes SplitPane through the canonical `split` container: bounded
positive weights and declared minima drive deterministic horizontal/vertical
integer allocation, theme-selected one-cell dividers support pointer-captured
neighbor resizing, exact dragged ratios persist across frames and are declared
for snapshots, and C++/Python declarative/runtime/binding/profile parity plus a
two-frame headless golden complete the staged Table 5.6 container set
(AVUI-LAY-011; **M5 ACTIVE**).
M4k-85 completes the optional derived-tag capability in both runtimes:
applications and widget types register a normalized read-only tag over exact
reactive-property dependencies, dependency changes recompute membership on the
single writer, live indexes and styles update only when membership flips, and
inspection exposes provenance/dependencies/activity/evaluation accounting
(AVUI-TAG-006; **M4 PARTIAL / SPEC-GATED**).
M6a-1 completes both normative View lifecycle profiles and runtime-owned View
state in C++ and Python: exact transition matrices, guarded WIP deadlines,
atomic one-damage switching, bounded retained state, lifecycle events,
worker-death stale projection, and successful-frame removal are implemented
(AVUI-RUN-027/028/043). The concrete optional worker supervisor remains
partial under AVUI-RUN-017; **M6 PARTIAL / SPEC-GATED**.
M6a-2 completes the shared bounded Schema 4.1 envelope and delivery-queue
foundation in C++ and Python: every message code, arbitrary-chunk decoding,
safe versioned JSON payloads, oversize-before-allocation rejection,
recoverable malformed-frame accounting/error replies, coalescing, and explicit
backpressure are implemented (AVUI-RUN-018/022; RUN-019/023 PARTIAL). The
HELLO/WELCOME connection and process supervisor are next; **M6 PARTIAL**.
M6a-3 completes strict HELLO/WELCOME negotiation in both runtimes: typed peer
roles, identities, pids, major/minor compatibility, safe codec selection,
minor-version capability degradation, compression negotiation, and bounded
run/view/config/theme context are implemented (AVUI-RUN-019/020). The native
process connection and supervisor are next; **M6 PARTIAL**.
M6a-4 completes the deterministic isolated-View worker-supervisor coordinator
in both runtimes: strict transport-bound identity/handshake, heartbeat
enforcement, bounded restart, stale View projection, safe decoder-error
handling, observable health, and graceful shutdown escalation are implemented
(AVUI-RUN-023 complete; AVUI-RUN-017 partial). Native process transports,
stdio/terminal-handle isolation, and parent-death enforcement are next; **M6
PARTIAL**.
M6a-5 completes the real POSIX isolated-View process transport in C++ and
Python: spawn-equivalent creation, private bounded framed socket I/O,
redirected standard streams, descriptor allowlisting, process-group teardown,
parent-channel EOF, Linux `PR_SET_PDEATHSIG`, worker-side endpoints, and
runtime-writer callback delivery are implemented and exercised against real
children (AVUI-RUN-017 partial; AVUI-RUN-030/031 advanced). The native Windows
CreateProcess/Job Object transport is next; **M6 PARTIAL**.
M6a-6 completes the matching native Windows isolated-View transport in C++ and
Python: suspended `CreateProcessW`, an exact inherited-handle allowlist, two
anonymous IPC pipes, `NUL` standard streams, assign-before-resume kill-on-close
Job ownership, bounded framed reader/writer/reaper coordination, worker-side
endpoints, and final-frame-before-exit ordering are implemented. Portable seam
tests, native-Windows conditional integration tests, and strict MinGW
cross-compilation cover the platform code without adding CI work. AVUI-RUN-017
is complete; revisioned View-model transfer is next (**M6 PARTIAL**).
M6a-7 completes revisioned isolated View-model transfer in C++ and Python:
strict bounded `VM_FULL`/`VM_DELTA`/`VM_REQUEST` payloads, canonical CRC32,
per-component revision arbitration, stale/out-of-order delta rejection,
automatic desync/revive/resize requests, accepted-frame-only delivery, and
recoverable malformed-payload accounting are implemented (AVUI-RUN-021;
**M6 PARTIAL / SPEC-GATED**).

## 1. What AVUI is

AVUI is a general-purpose terminal UI (TUI) framework: dual implementations
(AVUI/C++17 in `cpp/`, AVUI/Python 3.11+ in `python/`), embeddable library +
standalone declarative CLI runner, deterministic rendering, single-writer
runtime, bounded resources everywhere, optional MCP/AHP external-agent control
plane (disabled by default). The complete normative spec lives in
`docs/specs/00–16`. Files 10–16 define the control-plane protocols,
per-language APIs, persistence/plugins/observability, quality/security/
portability, acceptance/migration/traceability, and appendices. Reconcile
implementation decisions directly against those chapters; do not rely on
older handoff entries that describe them as missing.

The specs are highly structured: every normative statement has a canonical
requirement ID `AVUI-<AREA>-<NNN>`, ratified decisions `D-01..D-34`, and
corrections `C-01..C-12` (see `docs/specs/00-governance.md`). **Cite these IDs
in code comments and commit messages** whenever a constant, rule, or design
choice comes from the spec.

## 2. Hard rules (from the spec, non-negotiable)

- C++17 floor; C++20/23 only behind feature macros (D-04, AVUI-CPP-001).
- Python 3.11+ (D-21, AVUI-PY-001).
- `avui_core` has **zero terminal dependency** — no curses/termios/escape
  sequences. Verify with a grep sweep before committing.
- Single-writer discipline: only the runtime context writes to the terminal;
  workers never draw (P-1).
- Rendering is deterministic: DisplayList is a pure function of (view models,
  geometry, resolved styles, capabilities) (P-3, C-11).
- Everything bounded: queues, buffers, parsers, grammars have declared bounds
  with visible drop accounting (P-7).
- Canonical vocabulary only: Application/View/Overlay/Widget/Container/
  Provider/Model/Binding/Command/Backend/Canvas/Cell/DisplayList/DamageSet/
  FocusManager/Theme/Registry (AVUI-DOM-001/002). Legacy terms (Screen, Window,
  Component, DataSource) are documentation aliases only.
- Geometry: `Point{x,y}`, `Size{width,height}`, half-open rects; `row=y`,
  `col=x` are config/docs aliases only (C-04).
- MCP/AHP layer: D-27 requires it to be independently removable, but its
  protocol/security contract is absent with file 10. Do not expose a stub;
  `AVUI_ENABLE_MCP=ON` is rejected until a real adapter exists.
- No `git commit` without the user's standing instruction — **the user HAS
  instructed: commit often**. Use conventional-commit style messages
  (`feat(cpp):`, `chore:`, `docs:`, …), cite requirement IDs where relevant.

## 3. Repository layout

```
avui/
├── CMakeLists.txt          # top-level superbuild → add_subdirectory(cpp)
├── cpp/                    # AVUI/C++ (leads; Python ports later)
│   ├── cmake/warnings.cmake
│   ├── include/avui/       # public headers, include root = cpp/include
│   ├── src/                # mirrors include/
│   └── tests/              # GoogleTest, ctest-registered
├── python/                 # Python package; config stages 1–10 implemented
├── docs/specs/             # normative spec master set (DO NOT edit casually;
│                           # changes follow the ADR process in spec §1.2.3)
├── docs/decisions/         # ADRs (template: ADR-0000-template.md)
├── scripts/                # configure.sh / build.sh / test.sh / format-check.sh
│                           # gen_unicode_tables.py (UCD → bundled tables, M1c)
├── examples/               # runnable declarative command gallery + C++/Python API examples
└── vendor/                 # git submodules (relative URLs)
    ├── confy/              # retained Python configuration reference checkout
    ├── confy-cpp/          # retained C++ configuration reference checkout
    └── cmcpd/              # retained future MCP dependency; not yet consumed
```

## 4. Build & test

```sh
scripts/configure.sh   # cmake -S . -B build
scripts/build.sh       # cmake --build build -j
scripts/test.sh        # ctest + pytest
```

- CMake options: `AVUI_BUILD_TESTS` (ON), `AVUI_BUILD_EXAMPLES` (ON), and
  `AVUI_BUILD_ANSI_VT` (ON). Retired `AVUI_ENABLE_CONFY` and unavailable
  `AVUI_ENABLE_MCP` requests fail explicitly.
- GTest comes from the system package (1.14 at /usr/lib/.../cmake/GTest);
  FetchContent fallback exists but network may be unavailable.
- `enable_testing()` must remain in the top-level CMakeLists so root CTest sees
  registrations below `cpp/`.

## 5. Dependency facts (verified)

- **confy-cpp/confy**: retained reference checkouts only. Neither realization
  imports, links, or requires them; AVUI owns its canonical configuration
  pipeline directly.
- **yaml-cpp** 0.7+: required by AVUI itself for the M4 YAML 1.2 syntax front
  end. AVUI never calls yaml-cpp's language-object conversion or permissive
  scalar conversions: `config/source.cpp` owns the safe closed-tag/core-schema
  conversion into the JSON-compatible abstract model. JSON traverses the same
  parser because it is a YAML 1.2 subset (AVUI-CFG-003/005).
- **cmcpd/libcmcp** v0.1.0 (pre-1.0, API unstable — pinned reference):
  MCP spec 2026-07-28 exactly (AVUI's pin), client AND server, stdio +
  Streamable HTTP, zero-dep core, Apache-2.0. It is not consumed by AVUI until
  file 10 defines the adapter, grants, consent, and audit contract.

## 6. Current implementation state

### M0 — core substrate (COMPLETE, committed, 56–57/57 tests green)

- `core/geometry.hpp` — Point/Size/Rect, half-open algebra (AVUI-DOM-003)
- `core/state.hpp` — orthogonal state dimension enums (Table 3.7, AVUI-STA-001)
- `core/address.{hpp,cpp}` — avui:// one-pass percent codec, canonical
  comparison, Table 3.10 chain validation (AVUI-CTL-003/004/007)
- `runtime/queue.{hpp,cpp}` — 5-lane bounded queue, Table 4.7 capacities
  (63+1/256/1024/512/512), coalescing keys, per-lane overflow policies,
  counters, fairness caps 64/128/32/64 under 256/cycle (AVUI-RUN-033/034/039)
- `runtime/scope.{hpp,cpp}` — scope tree, cooperative cancellation,
  child-first teardown (AVUI-RUN-035/036)
- `runtime/scheduler.{hpp,cpp}` — Clock/SystemClock/VirtualClock, repeating
  timers w/ missed-tick coalescing, Debouncer/Throttler (AVUI-RUN-037/038)
- `runtime/application.{hpp,cpp}` — 8-state lifecycle FSM (CREATED→…→
  TERMINATED), sequence-numbered app.lifecycle.changed, fixed 11-step startup
  / 9-step shutdown with aggregated cleanup errors (AVUI-RUN-025..031);
  M4g-5 now attaches its backend/render actions through removable hook tokens.
- `runtime/session.{hpp,cpp}` (added M4g-5) — the executable single-writer
  owner over Application + Backend + FramePipeline, with explicit `run()` and
  deterministic `run_cycle()`, bounded backend waits/input batches, first-
  frame guard, writer identity, lane-0 host/EOF stop, and RAII restoration.

M0 interpretation notes (recorded by the implementing agent):
- `.`/`..` are unrepresentable as IDs (Schema 3.1) — rejected, not encoded.
- Queue lane 4 overflow = non-blocking rejection (PostResult::Rejected),
  poster retries.
- The 256/drain-cycle budget counts lane 0 against the total.
- Debounce/throttle leading edges fire synchronously; trailing via timer lane.

### M1 — headless rendering (COMPLETE)

#### M1a — rendering primitives (COMPLETE, 103/103 tests green)

- `render/style.{hpp,cpp}` — Color (default/named-16/256-indexed/RGB), Attr
  bitflags, frozen Style record with field-wise merge (AVUI-STY-001), and the
  degradation ladder truecolor→256→16→8→mono (AVUI-STY-004) with CIE76 ΔE for
  the 256 step (`nearest_xterm_256`, `degrade_color`, `degrade_style`).
- `render/cell.hpp` — Cell per Schema 5.2 (grapheme, width ∈ {0,1,2},
  continuation flag, resolved Style, optional link/meta), wide-lead/
  continuation factories, `well_formed()` invariant (AVUI-REN-002).
  Provisional `provisional_cell_width` marked TODO(AVUI-TXT-001, M1c).
- `render/canvas.{hpp,cpp}` — Canvas cell grid with wide-aware `set_cell`
  (painting over either half of a wide grapheme clears both, AVUI-REN-002)
  and bounded Painter (origin + clip, out-of-clip writes dropped and counted,
  AVUI-REN-004 production semantics). Provisional `Painter::write_text`
  (naive UTF-8 code points) marked TODO(AVUI-TXT-001, M1c).
- `render/display_list.{hpp,cpp}` — DisplayList/RunOp/ClearOp/Cursor per
  Schema 5.2 (`avui.display/v1`) with deterministic canonical JSON
  (lexicographic key order, integers only), validating parser (AVUI-REN-003).
- `render/damage.{hpp,cpp}` — DamageSet, K=16 rects, merge when bbox union
  ≤ 1.25× summed areas, full-frame promotion when damage >60% of viewport,
  bound overflow, epoch bump, or theme change (AVUI-REN-010, AVUI-BCK-011,
  AVUI-STY-007).
- `render/diff.{hpp,cpp}` — pure diff engine (AVUI-REN-011): maximal styled
  runs, one absolute move per run, gap tolerance 4, wide-footprint extension
  against old and new frames, `apply_transaction` with the exactness
  invariant property-tested (seeded mt19937, 300 iterations).

M1a interpretation decisions (recorded by the implementing agent):
- Style attribute merge is union (associative); attribute *removal* is not
  expressible via merge — the M2 cascade constructs resolved Styles instead.
- 256-step candidates are the xterm cube (16–231) plus the gray ramp
  (232–255); the system 16 are excluded per the spec's "nearest xterm-cube"
  wording. Ties resolve to the lowest index. The 16/8 steps also use CIE76
  over the system palette; 16→8 folds bright variants onto their base color.
- Color JSON encoding (Schema 5.2 leaves it open): `null` = default/unset,
  `{"n":i}` named 0–15, `{"i":i}` indexed 0–255, `{"r","g","b"}` truecolor.
- Painter clip precedence: new content never lands outside the clip and a
  wide grapheme split by the clip edge is dropped whole, but clearing the
  other half of an old wide footprint may blank one cell beyond the clip —
  the anti-ghost rule of AVUI-REN-002 wins for clearing only.
- Damage merge uses bounding-box union area (per the §5.2.6 worked example),
  integer thresholds (`4*u <= 5*(a+b)`, `100*dmg > 60*vp`); "exceeds 60%" is
  strict. Merging is greedy first-match with cascade.
- Diff runs may rewrite unchanged cells inside merged gaps and footprint
  extensions; the normative invariant is exactness, not minimality.
- `avui_core` directly requires `nlohmann_json` 3.11+; CMake finds and links
  that actual dependency without routing it through another library.

#### M1b — backend contract + headless backend + frame pipeline (COMPLETE, 142/142 tests green)

- `backend/capabilities.{hpp,cpp}` (ns `avui::backend`) — immutable
  CapabilityProfile per Schema 5.1 `avui.caps/v1` (AVUI-BCK-006) with
  deterministic canonical JSON round-trip. M4g-1 completed the backend-neutral
  layered-discovery contract (AVUI-BCK-007): terminal-specific adapters supply
  typed `TerminfoHints` and bounded/cache-aware `ActiveProbeResults`; the core
  combines those with environment hints, the bundled profile DB, and explicit
  overrides while recording deterministic source/probe provenance. The hard
  `TERM=dumb` posture cannot be elevated by `COLORTERM`, terminfo, or stale
  probe-cache evidence. Concrete terminfo calls and active terminal I/O belong
  to the separate ANSI/VT backend target, preserving AVUI-BCK-005.
- `backend/backend.hpp` — the Backend adapter contract (AVUI-BCK-004):
  initialize/shutdown (idempotent), size, normalized-event input
  (poll_event/pending_events), output transaction
  (begin_transaction/write_run/clear_region/set_cursor/hide_cursor/commit
  with a single flush), title, InputModes negotiation, capability access.
  Typed errors (AVUI-BCK-013): commit()==false is the recoverable signal;
  BackendError{Fatal} for terminal loss.
- `backend/headless.{hpp,cpp}` — HeadlessBackend (Table 5.2, AVUI-BCK-008):
  scripted size/resize (resize resets the cell matrix and refreshes only
  profile size fields, AVUI-BCK-006/011), scripted normalized input queue,
  failure injection (fail_next_commits recoverable, fail_next_commit_fatal),
  committed frame as Canvas / plain_text (Trim|Preserve) / styled_runs /
  canonical DisplayList snapshot, bounded recorded-frame history (default
  1024, drop-oldest + counter). Owns no clock.
- `runtime/event.{hpp,cpp}` (ns `avui`, NOT backend — the seq domain and
  clock are runtime-owned; may graduate further when M2 routing lands) —
  normalized immutable Event record per Schema 5.3 `avui.event/v1`
  (AVUI-EVT-001/002): Table 5.9 taxonomy validation (AVUI-EVT-003; exact
  names + `focus.scope.*` + reserved `user.*`, DS:EVT-002), avui:// target
  validation via core/address, sorted {shift,ctrl,alt,meta} modifiers,
  deterministic JSON round-trip, EventEmitter (Application seq domain +
  monotonic Clock).
- `render/pipeline.{hpp,cpp}` (ns `avui::render` — the pipeline is the
  AVUI-REN-007 subject; it consumes only the Backend contract interface) —
  the 10-stage frame pipeline: idle = zero work (no damage -> no frame, no
  backend calls, AVUI-REN-008), target_fps cap default 30 range [1,120]
  enforced under the injected Clock, queued structural mutations applied at
  frame boundaries (AVUI-REN-009), DamageSet accumulation, diff against the
  committed base, exactly one output transaction per frame, committed canvas
  advances only on successful commit and failed-commit damage is re-queued
  for retry (AVUI-REN-012, AVUI-BCK-013), resize-settle epoch bump + full
  damage promotion (AVUI-BCK-011), per-stage FrameMetrics, frame observer
  hook emitting the committed DisplayList (recording/replay hook, N-35).
  `Paintable` is the minimal M1b stand-in for the Widget contract (M2/M3).
- `render/display_list.{hpp,cpp}` — added `display_list_from_canvas()`
  (maximal styled runs, blank-skipping, wide-safe) used by pipeline stage 6
  and headless snapshots.
- Golden harness: `cpp/tests/golden/golden_harness.hpp` (test-only;
  Application + VirtualClock + HeadlessBackend + FramePipeline wiring,
  AVUI_UPDATE_GOLDEN=1 regeneration) + 3 scenarios in
  `golden/test_golden_scenarios.cpp` with committed JSONL goldens in
  `golden/data/` (mount+edit with cursor/title; timer-driven ticks + idle;
  resize settle). `AVUI_GOLDEN_DIR` compile definition points at the data
  dir.

M1b interpretation decisions (recorded by the implementing agent):
- commit() returns bool for recoverable output errors; fatal errors throw
  BackendError. Only successful commits arm the target_fps throttle, so a
  failed frame retries on the very next pass (AVUI-BCK-013).
- Discovery precedence at the historical M1b seam (terminfo was then stubbed;
  the production POSIX layer landed in M4g-2): bundled DB first,
  then env hints refine/override it, explicit override wins; NO_COLOR beats
  COLORTERM. Sources are recorded in `discovery.sources`
  ("profile-db"/"env"/"override").
- Mount/unmount in M1b promote full-frame damage; fine-grained subtree
  damage needs the real widget tree (M2).
- Cursor/title resolution at this historical milestone used the first mounted
  node, clipped to the viewport and capability-gated. Focus-aware,
  overlay-obscuring precedence subsequently landed in M3e-8 (AVUI-REN-014).
- Headless snapshot DisplayLists use the backend-local commit index as
  `seq` (the backend owns no application sequence domain); the pipeline's
  observer-captured DisplayLists carry the Application seq and are the
  golden artifact.
- Stage timings are measured with the injected Clock: 0 ms under
  VirtualClock by design, real ms under SystemClock.
- Event JSON parsers convert nlohmann type/access errors into the typed
  EventError / std::invalid_argument schema errors.

#### M1c — Unicode text engine (COMPLETE, 188/188 tests green)

- Bundled generated tables, **Unicode 15.1.0 pinned** ([SRC-C D-22]: no ICU,
  for cross-platform/Python parity). `scripts/gen_unicode_tables.py`
  downloads the pinned UCD files (GraphemeBreakProperty.txt, emoji-data.txt,
  EastAsianWidth.txt, DerivedGeneralCategory.txt, DerivedCoreProperties.txt
  for InCB/GB9c, GraphemeBreakTest.txt), caches them under `build/ucd/`
  (gitignored), and emits `cpp/src/text/unicode_tables.hpp` — sorted,
  merge-coalesced range tables + binary search (~67 KB header, ~2k ranges)
  with the Unicode version recorded in `tables::kUnicodeVersion`.
- `text/utf8.{hpp,cpp}` (ns `avui::text`, AVUI-TXT-001) — strict decoder
  (rejects overlongs/surrogates/out-of-range/truncated; mirrors the
  address.cpp rules without a dependency), U+FFFD substitution of maximal
  subparts (`decode_to_utf32`), and streaming `Utf8Decoder` (feed bytes, hold
  incomplete trailing sequences, `finish()` flushes with U+FFFD) — stage 1 of
  the file 06 §7 sanitization pipeline (parser pipeline itself is M3).
- `text/grapheme.{hpp,cpp}` — UAX #29 extended grapheme clusters, GB1–GB999
  including GB9c (Unicode 15.1 Indic conjuncts via InCB), GB11 ZWJ/ExtPict,
  GB12/13 RI pairs, Hangul, Prepend/SpacingMark. Validated against EVERY case
  of GraphemeBreakTest.txt 15.1.0 (1187 cases, committed at
  cpp/tests/text/data/, compile def `AVUI_TEXT_DATA_DIR`).
- `text/width.{hpp,cpp}` — UAX #11 widths under `TextPolicy`
  {utf8, emoji_wide, ambiguous_wide, ascii_only} (mirrors Schema 5.1
  unicode.* + render.ascii_only, AVUI-TXT-003; deliberately NOT
  backend::CapabilityProfile to keep core←text←render←backend acyclic).
- `text/sanitize.{hpp,cpp}` — untrusted-input sanitization (AVUI-TXT-002/006):
  decode-time tab expansion (width 8, cell-tracked), control policy
  U+FFFD | ^X caret notation, CSI/DCS/SOS/PM/APC/charset-strip, OSC ALWAYS
  stripped (BEL/ST/unterminated). `parse_ansi` SGR opt-in is
  TODO(AVUI-TXT-006, M3) in the designated text views.
- `text/positions.hpp` (header-only) — the four Table 3.4 index domains as
  distinct strong types (ByteIndex/CodePointIndex/GraphemeIndex/CellIndex),
  no implicit conversions; explicit potentially-failing conversions returning
  PositionResult{index, error} (AVUI-API-001/002). Byte domain is
  storage-only by convention.
- Canvas wiring: `Painter::write_text` now segments + measures via the engine
  (provisional_cell_width deleted); zero-width clusters get their own cell.
- Reduced motion (AVUI-TXT-007): `Scheduler::set_reduced_motion()` publishes
  preference edges to the WidgetTree. The tree synchronizes StyleEngine and
  FramePipeline state, repaints, and notifies mounted animated widgets. Theme
  base/part/indicator blink resolves steady, pipeline layout contexts turn
  marquee overflow into static ellipsis, and Label/ProgressBar visual timers
  stop and restart immediately as the preference changes. There is no
  transition subsystem yet; any future transition scheduler must consult the
  same preference before registering visual ticks.
- Bidi: unsupported in 1.0, logical order (AVUI-TXT-004, D-23); the domain
  types keep cursor/selection bidi-ready.

M1c interpretation decisions (recorded by the implementing agent):
- Width rule: cluster width = max of code-point widths; emoji =
  Extended_Pictographic ∪ Emoji_Presentation → 2 iff emoji_wide (checked
  BEFORE EAW so the flag actually gates emoji — most emoji are EAW=W);
  VS16 (U+FE0F) promotes a cluster to 2 (keycaps), VS15 (U+FE0E) demotes
  emoji promotion (text presentation); Mn/Me/Cf/Cc → 0; unassigned → 1.
- emoji_wide=false or !utf8/ascii_only: emoji render narrow (1), non-ASCII
  renders as one '?' cell (full glyph-set substitution is the M2+ layer).
- Sanitize: '\n' kept (line structure), '\r' treated per control policy,
  C1 has no caret form → U+FFFD under either policy; malformed/incomplete
  escape sequences at end of input are stripped; ESC before a non-sequence
  byte drops only the ESC. Tab-stop column tracks display cells with the
  default (narrow-ambiguous) policy — exact math belongs to layout.
- cell→byte conversion maps the second half of a wide grapheme to its
  cluster (hit-test semantics, not an error); index == length is a valid
  end position in all domains.
- The UCD conformance corpus test currently asserts ≥1000 cases ran (actual:
  1187 non-comment cases in GraphemeBreakTest.txt 15.1.0).
- KNOWN PRE-EXISTING ISSUE: scripts/format-check.sh fails on the whole tree
  (8804 violations incl. untouched files) — the repo has no .clang-format and
  the local clang-format 14 disagrees with whatever formatted it. Not an M1c
  regression; fix by pinning a .clang-format + reformat (separate task).

Historical M1 staging list: the `test` provider and the pipeline hook points
for style cascade, overlay composition, focus-aware cursor resolution,
content-rect clip chains, and event routing all subsequently landed by M3e-8
(AVUI-STY-003, AVUI-REN-013/014, AVUI-REN-004, AVUI-EVT-006).

### M2a — tag algebra (COMPLETE, 217/217 tests green)

- `tags/tag.{hpp,cpp}` (ns `avui::tags`, AVUI-TAG-001…005) — Tag model:
  `ns:name` grammar (≤32-char segments, 64-char normalized total), normalize
  (trim, NFC, ASCII lowercase) before storage/comparison/matching, typed
  `TagError` carrying the offending value + source location, reserved
  namespaces (`user` app-reserved, `sys`/`avui` framework-reserved →
  `validate_assignment` rejects for all four authorities), per-assignment
  `Provenance` {config, code, theme, plugin}. Derived tags: TODO stub only
  (AVUI-TAG-006, staged optional-capability).
- `tags/predicate.{hpp,cpp}` (AVUI-TAG-007…012) — the shared bounded
  predicate core: abstract `TaggableNode` (id, registered type name, tag
  assignments with provenance, pseudo-state projection, parent/child links —
  the M3 Widget will implement it), full §9.2.1 grammar (id/state/any/from/
  type/compact-type/prefix/tag atoms, precedence `!` > `,` > `|`, parens),
  whole-query normalization, complexity envelope (512 chars / 64 atoms /
  16 ORs per level / depth 8 — typed errors, never truncation), compile-once
  immutable `Matcher`, diagnostics with text+position+hint (unknown
  pseudo-state/authority = error, unknown type = lint warning, provably
  empty = lint warning), closed pseudo-state set from file 04 §5.5.1,
  `TypeRegistry` (file 05 stand-in), and the combined selector
  `event-pattern @ tag-query` (AVUI-TAG-012) evaluating against the M1b
  `avui::Event`, plus `compile_widget_targeting` enforcing the `*`-or-absent
  event-pattern rule.
- `tags/index.{hpp,cpp}` (AVUI-TAG-013/014/015) — live `TagIndex`: exact-tag
  map, namespace map, per-widget tag+provenance list, monotonic generation
  (one bump per mutation transaction); ID-index (file 02 §3.3.1) and
  per-type membership (file 05, AVUI-WID-002) stand-ins; queue-facing
  `post_*` helpers (Lane::Internal) plus direct `notify_*` application;
  query planner (indexable vs filter-only atoms, smallest-candidate-set
  driving term, named tree-scan fallback) with `QueryPlan::to_json()`
  diagnostics feeding `inspect --format json` later; results in document
  order (preorder, roots in mount order = overlay-stack order).
- Conformance corpora (AVUI-TAG-011, cross-language-ready JSONL):
  `cpp/tests/tags/data/tag_normalization.jsonl` (27 cases) and
  `cpp/tests/tags/data/selector_corpus.jsonl` (63 truth-table/diagnostic
  cases over the canonical fixture tree in `cpp/tests/tags/mock_node.hpp`).
  Compile def `AVUI_TAGS_DATA_DIR`.

M2a interpretation decisions (recorded by the implementing agent):
- NFC is identity over the closed ASCII tag/query grammars (no non-ASCII
  input canonically composes to pure ASCII), so NFC = strict UTF-8
  validation + ASCII fold; no normalization tables. Non-ASCII → rejected at
  grammar validation.
- Atom bound counts atoms AFTER compact-form desugaring (`Table.metrics` =
  2 atoms) — conservative reading of §9.2.2.
- Diagnostic positions are byte offsets into the normalized text (equal to
  char positions for ASCII selectors).
- `from(auth)` is node-local: ≥1 tag assignment on the widget carries the
  named provenance (the composable reading of Table 9.3).
- Document-order ranks derive from a preorder walk of the mounted roots,
  cached per structural generation (mount/unmount dirties; tag mutations do
  not). The historical mount-order stand-in is now backed by explicit overlay
  membership: WidgetTree synchronizes render and hit-test roots as all base
  roots followed by overlays in their mount order. Indexed sets are ranked at
  query time (O(candidates log candidates)), consistent with the
  AVUI-TAG-014 cost bound.
- Unknown-type atoms compile to match-nothing with the lint warning; the
  matcher binds the type at compile time, so later registration requires
  recompilation (compile-once, AVUI-TAG-009).
- The combined selector bounds the whole text at 512 chars
  (bounded-everything analogue, DS:SEC-009); the query half enforces the
  full §9.2.2 envelope.

### M2b — style/theme engine (COMPLETE, 254/254 tests green)

- `style/tokens.{hpp,cpp}` (ns `avui::style`, AVUI-STY-001) — semantic token
  model: `TokenTable` (normalized `ns.name` definitions; bounds mirror the
  tag bounds of §9.1.1), conventional token name constants
  (`surface.default`/`text.primary`/`status.error`/`focus.border` — the
  §5.5.1 examples; the token namespace is otherwise open), `StylePatch` (the
  theme-authoring form of a Style: whole-patch token base + per-field
  concrete-color-or-token refs + attrs), and `resolve_patch` — unknown token
  references are Error diagnostics with the offending field dropped, never
  crashes. `style::Diagnostic` mirrors the AVUI-TAG-010 diagnostic shape.
- `style/selector.{hpp,cpp}` (AVUI-STY-002) — the bounded style selector
  surface: type / `.class` / `#id` / descendant (whitespace) / the 11
  pseudo-states, compounds joined by the descendant combinator (≤8, the
  query-depth analogue). Every compound compiles through the M2a predicate
  core (`tags::compile_query`); the descendant combinator (greedy
  innermost-first ancestor walk) is layered on top — it is style-only per
  file 08 §9.2.4. Everything beyond the surface (`>`, `+`, `~`, `[...]`,
  `*`, `|`, `!`, parens, `ns:*`, `from(...)`, `type:Name`, `@`, `::`) is a
  parse error with a hint, never a reinterpretation; no specificity
  computation anywhere.
- `style/theme.{hpp,cpp}` (AVUI-STY-003…007) — the versioned reusable
  `Theme` (name + semver version + tokens + defaults + class rules with
  `parts` + ordered tag rules + state overlays + indicators + glyph sets),
  data-driven with a deterministic `to_json`/`from_json` round-trip
  (provisional `avui.theme/v1` shape pending files 07/11/12, M4). Glyph sets
  per AVUI-STY-006: ASCII (`+-|`, x/o/* marks) + light/heavy/double/rounded/
  dashed unicode sets; the Theme constructor seeds ASCII + the DS:THEME-003
  default indicators (disabled dim, stale ○+dim, error ✕+reverse, selected
  marker+reverse, focus heavy border). `compile_theme` validates: name/
  version, token resolution, selector conformance (core diagnostics rebased
  onto theme context), AVUI-STY-005 (every color-distinguished state carries
  a non-color indicator — attribute, explicit glyph, border weight, or the
  glyph set's state mark), AVUI-STY-006 (ASCII set must be present); any
  Error rejects the whole theme (AVUI-CFG-022 analogue: previous theme stays
  in force). `select_glyph_set` gates unicode sets on `unicode.utf8` with
  ASCII fallback + `force_ascii` (render.ascii_only) escape hatch.
- `style/resolve.{hpp,cpp}` (AVUI-STY-003) — the fixed chain as pure
  functions: defaults → class rules → class.part (via `resolve_part`) → tag
  rules in declaration order → instance style → state overlays in the fixed
  order disabled → stale → error → selected → focus (`StateOverlay` enum
  declaration order IS the application order). Field-wise later-wins via
  M1a's `Style::merge`; no specificity. Overlay applicability:
  disabled/error/selected/focus project from the closed pseudo-state set;
  stale projects from provider freshness (new `TaggableNode::stale()`).
- `style/engine.{hpp,cpp}` (AVUI-STY-003/004/007, AVUI-STA-006) — the
  `StyleEngine` the pipeline's style stage (file 04 §5.2.5 stage 2) will
  call: frozen resolved Styles per node with caching and explicit
  invalidation dependencies — `invalidate_state` (node + descendants, since
  descendant selectors may match on ancestor state), `invalidate_tree`,
  `set_capabilities` (re-runs the AVUI-STY-004 ladder; NO_COLOR → mono),
  theme change. Atomic theme change (AVUI-STY-007): `post_theme_change`
  posts one Lane::Internal transaction that swaps the theme, drops the
  style cache, bumps `theme_epoch()` (the backend color-pair cache drop of
  AVUI-BCK-012 keys off it), and promotes the DamageSet to full frame
  (`DamageSet::promote_full` — the existing M1a hook; no DamageSet change
  needed). Cache hit/miss/invalidation counters exposed via `stats()`.
- `TaggableNode` (tags/predicate.hpp) gained two defaulted virtuals —
  `instance_style()` (chain tier 5) and `stale()` (freshness projection,
  file 06 §7.6.5) — backward compatible with M2a implementations; the M3
  Widget contract should adopt both.
- Tests: `cpp/tests/style/` (mock_widget.hpp + 5 files, 37 tests).

M2b interpretation decisions (recorded by the implementing agent):
- The chain tier "class" = the widget's class tag (style-role tags like
  `button`; file 08 §9.5.1 calls apply-style-class tags "style classes"),
  matched as a tag predicate; tier "tag rules" = every other selector form
  (type, ID, descendant, pseudo-state compounds) in declaration order.
  Tier membership is structural (theme sections `classes`/`rules`), not
  inferred from selector shape.
- `class.part` rules are structured data (ClassRule.parts), not a selector
  spelling — part-targeted rules attach to class rules only; the M4 theme
  loader owns any textual spelling of parts.
- Class/ID suffixes scan ident chars [A-Za-z0-9-_] only; namespaced/dotted
  tags are not addressable through the class-selector spelling (the tag
  query surface covers them). The explicit `type:Name` form is rejected as
  query-surface spelling.
- error/stale/selected states inherently satisfy AVUI-STY-005 through the
  glyph set's marks (x/o/* in ASCII, ✕/○/● in unicode sets), so the
  color-only validation error bites for disabled/focus when an author
  strips their attribute/border indicators.
- Part styles derive from the node's resolved base, then class.part patches
  merge in declaration order; re-applying state overlays would be a
  merge-idempotent no-op and is skipped.
- Instance part styles are not in the chain ("instance style" is one tier);
  widgets wanting per-part instance overrides use tags + class.part rules.
- Theme JSON color/attrs encodings reuse the M1a Schema 5.2 conventions;
  custom glyph *strings* do not round-trip in the provisional JSON shape
  (kind names only) — M4 owns the full theme-document schema.

### M2c — layout engine + core container policies (COMPLETE, 314/314 tests green)

Per docs/specs/04-rendering-layout-input.md §5.4 (AVUI-LAY-001…011). New
namespace `avui::layout`:

- `cpp/include/avui/layout/` + `cpp/src/layout/`: units (6 length units +
  parser + resolution, LAY-001/002), distribute (integer distribution,
  LAY-003/004), box (box model + collapse tracker, LAY-006, header-only),
  overflow (6 overflow policies, LAY-005/008), node (LayoutNode interface +
  LayoutContext + Axis + InvalidationCause), inspect (LayoutRecord +
  LayoutRecorder, deterministic JSON, LAY-010), containers (StackLayout
  v/h, DockLayout, OverlayLayout w/ absolute positioning, ScrollLayout;
  FlexLayout/GridLayout were staged here and are now completed by M5c-1 under
  AVUI-LAY-011), fallback (too-small fallback, LAY-007, header-only), engine
  (LayoutEngine
  settle loop + oscillation detection, LAY-009).
- Pipeline opt-in wiring: `PipelineConfig::min_size` (default nullopt = off,
  keeps M1b behaviour) + `FrameMetrics::too_small`; when the viewport is
  below `layout.min_size` the pipeline skips measure/arrange/paint of nodes,
  paints a centered clipped "terminal too small" message via the Painter,
  and suppresses the cursor (LAY-007).
- Tests: `cpp/tests/layout/` (mock_layout_node.hpp + 6 files, 59 tests).
  "layout.oscillation" and "widget.collapsed" were already in the Table 5.9
  event taxonomy (cpp/src/runtime/event.cpp); the engine's diagnostic sink
  wires to EventEmitter in tests.

M2c interpretation decisions (recorded by the implementing agent):
- **Distribution algorithm (documented deviation)**: the spec-literal
  "floor shares + leftover one cell at a time in declaration order" is NOT
  monotonic (weights 3,1,1,3: remainder 5→[2,1,1,1], 6→[3,1,0,2]),
  violating AVUI-LAY-004. The implementation uses per-cell smooth weighted
  rotation (SWRR, ties → declaration order, prefix-consistent in cell count
  ⇒ monotone for constant weights); coincides with the spec rule for equal
  weights. Pinned by `ApportionmentMonotonicityCounterexample`.
- Unified class-priority allocation = reverse of shrink order: classes
  Cells→Percent→Auto→Elastic claim in order; the first class that does not
  fit shares `remaining − Σminima` via SWRR with **constant claim weights =
  declared sizes** (cells n / percent p / auto intrinsic), NOT resolved
  claims (resolved percent claims vary with availability and break
  prefix-consistency). Caps = resolved desired; minima assigned first;
  lower classes sit at minima; `over_constrained` only when a class's
  minima (or gaps) exceed what remains → §5.4.4 too-small report.
- **Percent monotonicity caveat (ADR / spec-clarification candidate)**: with
  percent tracks, simultaneous floor crossings transfer ±(k−1) cells to/from
  lower-priority tracks even in tame layouts (50%+50%+1fr at avail 11→12
  gives fr 1→0). LAY-004 monotonicity is therefore property-tested only
  over constant-claim layouts (cells/auto/fr/fill/minmax-cells) and
  cells+percent mixes; percent tracks individually stay monotone.
  Sum-exactness (Σextents + gaps + trailing_slack == available) is tested
  over all unit kinds including percent.
- Sum-exactness interpretation: `trailing_slack` (unclaimed extent when no
  fr/fill claimant) counts toward the LAY-004 accounting like a gap.
- `fill` weight = 2^20 ("large weight", §5.4.1); percent resolves against
  the ORIGINAL axis extent (pre-gap); gaps are fixed and never shrink;
  minmax cross-unit min>max inversion resolves to the max bound (plain
  clamp). Value caps: cells ≤ 1e6, percent ≤ 10000, fr weight ≥ 1 (fr(0)
  rejected), `*` = 1fr; parse spellings exactly
  `cells(n)/percent(p)/fr(w)/*/auto/fill/minmax(inner, bound, bound)`, no
  nesting, bare integers NOT accepted.
- Dock: edges per child index (default Top), first declared Fill child else
  last visible child fills; configured extents optional per child; dock
  percent resolves against the REMAINING extent at claim time; extra Fill
  children get zero extent.
- Scroll: one child at full intrinsic extent; the scrolled axis is measured
  with constraint 1e6; offsets clamp to [0, extent−viewport]; extra
  children are zero-arranged.
- Inspection records are emitted BEFORE `child->arrange` so record order is
  document/preorder (AVUI-DOM-008). COLLAPSED-visibility children get zero
  rects and no records; HIDDEN children participate in layout (Table 3.7).
  `CollapseTracker` dedups `widget.collapsed` per (id, epoch).
- Engine: passes until the (id → measured, arranged) snapshot repeats, ≤
  `layout.max_passes` (default 4, 0 clamps to 1, LAY-009); on
  non-settlement geometry falls back to the last stable snapshot retained
  across `run()` calls, else the pass-1 result; `OscillationDiagnostic`
  (per-pass samples per participant) goes to a sink callback. The fallback
  is data-level — applying it to the tree is M2d pipeline wiring.
- Too-small message text ("terminal too small", 18 cells) is not pinned by
  the spec; min size default 20×5 (LAY-007), configurable via
  `PipelineConfig::min_size`.

Historical M2d staging list: FocusManager/modal FSM, input normalization,
commands/keymaps, event routing, and style/layout pipeline wiring landed in
M2d below. Overlay composition and focus-aware cursor precedence rode with the
real widget tree and landed in M3e-8 (AVUI-REN-013/014).

### M2d — focus, input, events, commands + pipeline wiring (COMPLETE, 389/389 tests green)

Per docs/specs/04-rendering-layout-input.md §5.6 (AVUI-FOC-001…008,
AVUI-EVT-001…013, AVUI-CMD-001…004). New namespaces `avui::events`,
`avui::focus`, `avui::input`, `avui::commands`:

- `events/node.{hpp,cpp}` — the single abstract tree node for focus,
  routing, and hit testing (the M2d stand-in the M3 Widget implements once,
  alongside TaggableNode/LayoutNode): orthogonal state-dimension projections
  (mounted/visibility/enablement/availability), focusable + tab_index,
  frame_rect, PointerPolicy {Auto, None, ChildrenOnly}, clips_children,
  address(), activation_command(). Free helpers chain_to/effectively_visible/
  within_subtree/preorder/hit_test (roots base-first, topmost overlay LAST;
  children last-first; zero-sized never hit, AVUI-DOM-003). A destroy-
  listener hook (~Node notifies; listeners compare pointers, never
  dereference) backs AVUI-FOC-004 dangling-focus protection and AVUI-EVT-011
  capture-revoked-on-unmount. Accessors are named parent_node()/child_node()
  because TaggableNode's parent()/child() differ only in return type — a
  single class cannot implement both spellings.
- `focus/focus_manager.{hpp,cpp}` — the central FocusManager (FOC-001):
  eligibility 6-tuple (FOC-002), deterministic traversal tab_index-ascending
  then preorder with Tab/Shift-Tab wrap and optional spatial navigation
  (FOC-003/008), relocation next→previous→default/root→first-eligible→none+
  diagnostic (FOC-004), scope stack with per-scope history (FOC-005; the
  inactive scope's `focused` member IS its history), the ordered sequence
  focus.request (cancellable via delivery returning false) → focus.out →
  focus.within → focus.in (FOC-006), the modal trap FSM
  UNTRAPPED/TRAPPING/TRAPPED/RESTORING with violation counting, empty-modal
  unwind + focus.trap.empty, outside-press Reject/Dismiss policies, atomic
  suspend/restore of the whole stack for view switches, and an oscillation
  bound via Config::max_depth=16 (D01:FOC-010). Destroyed focused widgets
  are pointer-cleared automatically via the node destroy listener;
  reevaluate() relocates from the null anchor.
- `input/keys.{hpp,cpp}` — KeyChord with canonical spellings (modifier
  order Ctrl,Alt,Shift,Meta; letters uppercase; F1–F24) + parse_key_chord
  (trailing-+ handled: "Ctrl++").
- `input/normalizer.{hpp,cpp}` — the byte-stream decoder (EVT-004/005,
  Schema 5.3): Clock-injected 25 ms ESCDELAY (pending buffer; feed()
  resolves a held sequence once elapsed ≥ delay; poll_timeouts();
  end_of_input() → shutdown_requested), CSI/SS3 function keys with modifier
  params, X10 + SGR-1006 mouse, bracketed paste with a 1 MiB cap (truncated
  flag), mouse-motion coalescing within one feed, one input.text event per
  grapheme cluster via text::graphemes.
- `commands/commands.{hpp,cpp}` — CommandRegistry (CMD-001…004): metadata
  registry + ArgSchema validation (unknown args rejected), HandlerTier
  {Application, ViewScope, WidgetLocal} first-enabled-wins precedence,
  is_enabled never executes (CMD-002), Pending + complete()/cancel() by
  correlation id, command.invoked/completed/failed/cancelled events with
  trace_id propagation (auto "cmd-N" when empty).
- `commands/keymap.{hpp,cpp}` — the six Table 5.10 layers (CMD-003);
  effective() walks high→low with scope matching (the Widget layer matches
  the focused chain including ancestors) and when-predicates (false ⇒
  neither fires nor shadows); reserved emergency bindings Ctrl+Q/F10 →
  app.quit and Ctrl+\ → app.diagnostics_dump are unshadowable (EVT-009;
  add_binding rejects them silently); a same chord+layer+scope duplicate is
  a KeymapConflict configuration error naming both provenances (CMD-004).
- `events/router.{hpp,cpp}` — capture → target → bubble routing (EVT-006)
  with handled/default-prevented/stop-propagation semantics, handler
  exceptions → widget.error event + diagnostic, never propagate (EVT-007),
  dispatch depth cap 16 with drop+log-once-per-cycle (EVT-008), emergency
  bindings fire before any widget handler (EVT-009), hit testing + pointer
  capture with eligibility revocation (cancel event) and exactly-once
  activation when press target == release target (EVT-010/011),
  keyboard/pointer activation convergence on the same semantic command
  (EVT-012), and input.key.unhandled when nothing claims a key.
- `events/channels.{hpp,cpp}` — ChannelHub pub/sub (EVT-013, TAG-012):
  lifecycle-scoped subscriptions via Scope::on_cleanup, combined
  `event-pattern @ tag-query` selectors through tags::compile_combined;
  keyboard-matching patterns (Any, exact input.key.*, globs input /
  input.key) are rejected with a "channel.keyboard" diagnostic and
  input.key.* is refused at publish (D01:EVT-022).
- Pipeline wiring (render/pipeline.{hpp,cpp}): Paintable gained defaulted
  taggable_node()/layout_node() dual-interface hooks (M3 Widget implements
  all interfaces directly and the hooks disappear); set_style_engine runs
  stage-2 resolution over mounted taggable duals with invalidate_tree on
  structural changes (AVUI-STY-003); set_layout_root runs LayoutEngine::run
  for stages 3/4 instead of the legacy per-node full-viewport
  measure/arrange (AVUI-LAY-009), applying oscillation-fallback geometry
  recursively — the caller must set LayoutEngine Config::min_size=nullopt
  because the pipeline owns the too-small gate; FrameMetrics gained
  layout_passes/layout_oscillated.
- Tests: cpp/tests/{input,focus,commands,events}/ + test_pipeline_wiring.cpp
  (73 unit tests) and the golden E2E golden/test_golden_m2d.cpp (2
  scenarios: keyboard Tab traversal + Enter activation; SGR-1006 mouse
  click activation convergence — the goldens m2d_focus_activation /
  m2d_mouse_activation.jsonl show the non-color focus indication (brackets,
  AVUI-FOC-007) and theme-resolved styles in the committed cells).

M2d interpretation decisions (recorded by the implementing agent):
- PointerPolicy: None = the whole subtree is pointer-transparent;
  ChildrenOnly = the widget itself is never hit but its children are (the
  spec names the three policies without defining the none/children-only
  subtree split).
- The relocation anchor is the PREORDER position of the lost widget;
  tab_index reordering does not change the anchor (FOC-004).
- A cancelled focus.request leaves focus unchanged and emits only the
  vetoed request event — no out/in traffic.
- Dangling-focus/capture safety is automatic via events::Node destroy
  listeners (FocusManager watches every ScopeState::focused, Router watches
  capture_/press_target_; dead nodes are pointer-compared only). A dying
  capturer is cleared silently — no cancel event can be delivered to it.
- Key decoding: 0x00 → Ctrl+Space, 0x08 → Ctrl+H (Backspace is 0x7F only),
  0x0A/0x0D → Enter; F13–F24 use the rxvt tilde codes CSI 25/26/28/29/31–38~.
- Bracketed-paste payload size counts bytes received; excess is truncated +
  flagged, never unbounded (P-7).
- input.text events are per grapheme cluster of each feed; a combining mark
  split across feeds starts a new cluster (documented caveat; the M3 input
  pump feeds complete reads).
- Nested Config structs with NSDMI members cannot be a defaulted `= {}`
  argument in-class under GCC; FocusManager/Router use a two-constructor
  pattern instead.
- gtest fixtures must be uniquely named per translation unit (a shared
  `Fixture` class name collides at link time); M2d uses NormFixture /
  FocusFixture / ModalFixture / CommandsFixture / KeymapFixture /
  RouterFixture / ChannelsFixture / WiringFixture.
- scripts/format-check.sh is still broken repo-wide (known pre-existing
  issue: no pinned .clang-format; clang-format 14 defaults ≠ repo style).
  M2d files were formatted with an explicit repo-approximating style:
  `{BasedOnStyle: LLVM, IndentWidth: 4, ContinuationIndentWidth: 4,
  PointerAlignment: Left, PackConstructorInitializers: NextLine,
  AllowShortCaseLabelsOnASingleLine: true}` — do NOT run bare
  `clang-format -i` (its 2-space LLVM default mangles the repo style).

### M3a — Widget base contract + reactive properties + widget registry (COMPLETE, 440/440 tests green)

Per docs/specs/05-widget-catalog.md §6.1 (AVUI-WID-001…010) and
docs/specs/02-concepts-model.md §3.4 (AVUI-STA-003…006). Namespace `avui`
(the Widget is `avui::Widget`); headers `cpp/include/avui/widget/`, sources
`cpp/src/widget/`. The M2a/M2c/M2d test mocks were deliberately NOT
refactored (they pin the interface contracts; zero churn on green suites).

- `widget/property.hpp` (header-only, AVUI-STA-003/005/006) —
  `InvalidationClass` {Semantics, Paint, Style, Arrange, Measure, Tree,
  Full} (see interpretation notes: file 02 credits these to file 04, which
  never defines them — this header owns them), `PropertyDeclaration<T>`
  (initial, normalize/validate, equality policy, invalidation class,
  serializable/config-eligible flags), `Property<T>` with observer hooks,
  `PropertyCoordinator` (per-widget host: invalidation sink, diagnostic
  sink, counters, transaction deferral), `PropertyTransaction` RAII
  (§3.4.2: values apply immediately, notification + invalidation deferred
  to the outermost commit; net-zero changes never notify; NO rollback —
  documented). Cycle detection + depth bound (kMaxObserverChainDepth = 16,
  the events.max_depth analogue) via a notification stack; rejected
  reentrant assignments leave state consistent and produce
  `property.cycle` / `property.reentrancy-depth` diagnostics naming the
  chain (AVUI-STA-006). Equal normalized assignment is a no-op.
- `widget/widget.{hpp,cpp}` — `avui::Widget` implementing all four
  interfaces at once: tags::TaggableNode + layout::LayoutNode +
  events::Node + render::Paintable (the `taggable_node()`/`layout_node()`
  Paintable hooks now return `this`; they stay for M1b-only Paintables).
  Stable ID + provenance, tags via assign_tag/unassign_tag (transactional
  with the tag index when mounted, AVUI-TAG-013), the four orthogonal
  dimensions with setters that mark invalidation + invalidate style +
  reevaluate focus, closed pseudo-state projection (incl. focus via the
  FocusManager, interaction-dimension value projections), interaction
  dimensions with declared-value validation (AVUI-WID-004), layout
  constraints (min/max clamp + box model + collapsed flag), lifecycle FSM
  UNMOUNTED→MOUNTED→DISPOSING→DISPOSED with the 9 Table 6.1 hooks,
  style role (carried as a Code-provenance bare tag so `.class` selectors
  and tag queries match), `style_parts()`, instance style, stale
  projection, `resolved_style()` (stage-2 cache pull), `emit_event` via
  the tree emitter (dropped+counted when unmounted), `inspect()` JSON
  (AVUI-WID-005, read-only), `declare_persistence_field` (AVUI-WID-006 —
  declaration only; snapshot mechanics TODO(spec file 13)),
  `structural_path()` (diagnostics only, AVUI-DOM-007). Paint: on_paint +
  children through the bounded Painter; HIDDEN/COLLAPSED not painted; the
  §5.4.4 `·` dot at collapsed 1x1. Widget scope (ScopeKind::Widget) created
  at mount, cancelled by on_unmount, torn down at dispose.
- `widget/presentation.{hpp,cpp}` — Table 6.4 (AVUI-WID-007…010):
  `PresentationState` (Normal + the 7 spec states),
  `PresentationStateMachine` (transitions, configured empty_text defaulting
  to `(empty)`, golden-exact placeholders: `(empty)`, `loading…` (U+2026,
  file 04 §5.3.5), and fixed non-color text markers `(stale)`/`(degraded)`/
  `(error)`/`(unavailable)`/`(denied)` — AVUI-WID-008), `Freshness` +
  `presentation_for_freshness` hook (AVUI-WID-009; full provider mapping
  M3b), and the `DataWidget` mixin (machine + availability/stale
  projections + placeholder paint + inspect). Containment (AVUI-WID-010):
  the machine never touches focus.
- `widget/registry.{hpp,cpp}` — `WidgetRegistry` + `WidgetRegistration`
  (name, type_name spelling, config_schema placeholder, state_version,
  capabilities map, origin, factory, override_existing), duplicate rules
  with both-origins diagnostics (§6.5.1, AVUI-WID-035), deterministic
  sorted enumeration, `create()` for the M4 declarative loader, and the
  §6.5.2 sketch shape `avui::registry::register_widget<T>(reg)` /
  `(registry, reg)`. This is the canonical Registry pattern instance;
  CommandRegistry keeps its M2d API (no forced abstraction).
- `widget/widget_tree.{hpp,cpp}` — `WidgetTree` (design decision: keeps
  Application untouched): mount_root/mount/unmount/reparent/dispose, the
  Application ID index stand-in (AVUI-DOM-006 duplicate diagnostics naming
  both claimants + provenance, `DuplicateIdError`), tag-index mount/tag
  notifications, type-name mirroring into `TagIndex::types()`, style
  invalidate_tree/invalidate_state, focus reevaluation on unmount/hide/
  disable, non-owning pipeline attach, `note_frame_committed()` on_ready
  seam, suspend_all/resume_all, invalidation routing (Paint → rect damage;
  Style → invalidate_state + rect; Arrange/Measure/Tree/Full → full frame;
  Semantics → nothing visual). Hook dispatch: on_create synchronous before
  insertion; on_dispose synchronous (Table 6.1); the other 7 hooks posted
  to Lane::Internal with weak-token liveness guards; hooks queued after
  on_unmount are dropped and counted (Table 6.1).
- Pipeline coordinated change (render/pipeline.{hpp,cpp}): mount entries
  are now `NodeEntry{id, node, owner}`; new `mount_ref(id, Paintable*)`
  non-owning mount for tree-owned widgets; unmount of a non-owned node
  drops it from the paint list SYNCHRONOUSLY (external lifetime — the
  pipeline must never retain a dangling pointer) while keeping structural
  damage accounting; unmount of a pending mount cancels it outright.
  Owned-mount semantics unchanged (all M1b/M2d tests untouched).
- core/state.hpp gained spec-spelling `to_string` for the five dimension
  enums (inspection/diagnostics).
- Tests: `cpp/tests/widget/` (test_widgets.hpp shared real-Widget fixtures
  + 5 suites, 46 tests) and the golden E2E `golden/test_golden_m3a.cpp`
  with committed golden `golden/data/m3a_widget_tree.jsonl` (mount →
  `(empty)` → `loading…` → Normal; themed fg pinned).

M3a interpretation decisions (recorded by the implementing agent):
- **InvalidationClass ownership**: file 02 §3.4.2 says the invalidation
  classes are "defined in file 04", but file 04 never defines them (draft
  gap) — `widget/property.hpp` owns the enum.
- **on_create timing**: C++ cannot virtual-dispatch from the base
  constructor, so the framework invokes on_create exactly once at the
  first touchpoint (WidgetTree::mount, whole subtree preorder, before
  insertion) — the "construction completes" edge of Table 6.1.
  on_create/on_dispose run synchronously; the other 7 hooks are
  queue-dispatched (Lane::Internal).
- **Hook liveness**: queued hook lambdas capture a weak alive-token +
  raw pointer; destroying a widget before the drain turns pending hooks
  into no-ops (no dangling). on_unmount arriving after dispose() is
  dropped and counted.
- **Style role as tag**: the style role is a bare Code-provenance tag on
  the widget (default = lowercased type name), reusing the M2b class-tier
  machinery instead of a parallel concept.
- **Type-name spellings**: config names are lowercase-hyphenated
  (`text-input`); the tag/type-registry spelling derives by uppercasing
  the first char (`Text-input`, valid per §9.2.1). Widget::type_name()
  returns the registered spelling.
- **Reparent**: the explicit reparent operation keeps the widget MOUNTED
  (no lifecycle re-entry — the spec names no hooks for it); tag-index
  document-order state is refreshed via unmount+mount notifications;
  visibility edges fire on_show/on_hide if occlusion changed.
- **Mount/unmount structural discipline**: tree mutations apply immediately
  on the UI thread (single-writer); only the hooks ride the queue. The
  pipeline's own structural application still happens at frame boundaries
  (AVUI-REN-009) via mount_ref/pending lists.
- **Single-mount instances**: legal transitions make DISPOSING terminal
  (→ DISPOSED only), so an unmounted widget instance is never remounted;
  a new instance is created instead (file 05 §6.1.1).
- **Focus on Loading**: FOC-002 eligibility requires Availability::AVAILABLE,
  so a Loading placeholder is focus-ineligible (the M2d tuple semantics);
  Table 6.4's "widget remains focusable" row applies to Empty. Flagged as
  a spec-clarification candidate (placeholder focus during Loading).
- **Widget scope teardown**: torn-down widget scopes are not detachable
  from their parent scope (M0 Scope has no remove-child); they accumulate
  as inert torn-down children until the parent tears down. Acceptable for
  M3a; revisit if long-lived views churn many widgets.

Historical M3 scope after M3a (superseded): M3b providers, M3c process/
parsers/backpressure, M3d models/bindings/transforms, and M3e baseline widgets,
containers, virtualization, clip chains, overlay composition, and cursor
precedence have all landed. See the detailed sections below.

### M3b — provider core: manager, lifecycle FSM, envelope, types, freshness (COMPLETE, 500/500 tests green)

Per docs/specs/06-data-command-sources.md §7.1–7.2 + §7.6.5
(AVUI-DAT-001…011, 038, 039). New namespace `avui::data`; headers
`cpp/include/avui/data/`, sources `cpp/src/data/`.

- `data/sample.{hpp,cpp}` — the Schema 7.1 `avui.sample/v1` envelope
  (AVUI-DAT-009): value (nlohmann::json), monotonic `timestamp_ms`,
  optional display-only `wall_timestamp_ms`, per-instance `sequence`,
  `source_id` provider address (validated via core/address, must be a
  `provider` object), quality ∈ {good, stale, degraded, error}, object
  `metadata`. Deterministic canonical JSON (sorted keys, `$schema` like
  Event/DisplayList) — a shared conformance artifact.
- `data/provider.{hpp,cpp}` — the Provider abstraction: ProviderMode
  Pull/Push, PollResult (ok/value/replace/degraded/error/exit_code/
  duration/malformed/metadata + `no_sample` for empty successful sweeps),
  ProviderConfig with the full Table 7.9 scheduling surface (interval,
  interval_from, initial_delay, run_on_start, timeout [advisory until M3c],
  jitter, retry max/backoff/base/cap, stale_after, overlap declaration,
  coalesce), ProviderCounters, and the 8-state FSM (Tables 7.2/7.3,
  AVUI-DAT-006): `legal_provider_transition` pins exactly the Table 7.3
  matrix; illegal edges throw ProviderError carrying current state +
  attempted operation. Every transition publishes ProviderStateChange
  (address, from/to, reason code, error digest, restart count) through the
  manager (AVUI-DAT-007). The base owns the polling engine: scheduler-only
  acquisition (AVUI-DAT-002), run-on-start/initial-delay, from-completion
  interval with injected-jitter stream (DS:DATA-015), exponential/fixed
  backoff, stale_after one-shot timers, and the FAILED slow probe at
  retry.cap (self-healing, AVUI-DAT-008). Last-good value+timestamp are
  retained by the lifecycle and never discarded (Table 7.3 rule 2).
  Provider-scope cleanup stops the provider with reason `scope-cancelled`
  (cancellation distinct from failure, AVUI-DAT-003).
- `data/manager.{hpp,cpp}` — ProviderManager: registration + avui://
  address assignment (`avui://app/{app}/provider/{id}`), per-provider
  ScopeKind::Provider scopes, one acquisition per provider with lane-2
  fan-out to N subscribers (AVUI-DAT-001/004; polls counted), envelope
  normalization (manager assigns quality/sequence/timestamp/metadata),
  latest-value coalescing via a pending slot (a coalesced post upgrades to
  the NEWEST envelope — the queue absorbs into the pending fn, so the fn
  reads the slot), append streams never coalesce, post-stop deliveries
  dropped+counted (Table 7.3 cleanup), `provider.state.changed` Events in
  the Application seq domain with a synchronous diagnostics observer tap
  (file-13 seam) + lane-2 state-subscriber fan-out (bindable, D01:DAT-009),
  restart with fresh scope + restart counter, idempotent shutdown.
- `data/registry.{hpp,cpp}` — ProviderRegistry mirroring the M3a
  WidgetRegistry shape (Table 7.7, AVUI-DAT-010): all 12 types registered
  with mode/kind-default-merge/applicability metadata, duplicate/override
  rules (§6.5.1 applied to providers), provisional JSON type-config
  factories (M4 owns the real `avui.provider/<type>.config/v1` schemas).
  command/command-stream/system factories throw ProviderError naming M3c;
  http/stream-socket are optional-capability TODO stubs; callable/channel/
  combined are code-only (no serialized callables ever).
- `data/providers.{hpp,cpp}` — the M3b core types: `static` (one-shot),
  `callable` (registered std::function), `timer` (scheduler ticks,
  VirtualClock-friendly, payload `{"tick","timestamp_ms"}`), `file`
  (read: whole-file bounded reads with truncation error past max_bytes;
  tail: mtime/size polling, bounded reads from a remembered offset,
  size-shrink rotation reset, `no_sample` quiet sweeps; the periodic sweep
  IS its self-healing probe), `channel` (ChannelHub subscription
  lifecycle-scoped to the provider scope, normalizes events into the
  envelope stream, append), `combined` (latest-all/latest-any over ≥2
  members through the manager's fan-out; join-by-sequence-window rejected
  pending M3c buffers), and `test` (AVUI-DAT-011: scripted (delay,
  value-or-error) steps on the virtual clock with fault injection —
  non-OK exits, timeouts, mid-stream kill, overflow/truncation, malformed/
  degraded, sustained flood, sequence gaps — traversing the identical
  lifecycle/envelope/queue path as production providers).
- `data/freshness.{hpp,cpp}` — Table 7.20 (AVUI-DAT-038/039):
  `evaluate_freshness` pure function (no-sample-yet → loading row;
  good/stale/degraded/error; binding-level stale_after precedence over the
  provider window; monotonic only), `presentation_for_evaluation` (through
  the M3a AVUI-WID-009 hook), and `FreshnessAttachment` — the provisional
  provider→DataWidget wiring, REPLACED in M3d by a thin wrapper over a real
  Schema 7.2 Binding (same public API; see the M3d section).
- Small additive change: `Application::clock()` accessor (the M0
  Application owned the injected clock without exposing it).
- Tests: `cpp/tests/data/` (5 suites, 60 tests): envelope round-trip/
  determinism/validation, FSM matrix + event seq/ts + backoff/probe timing
  under VirtualClock + scope-cancel teardown, manager fan-out/coalescing/
  addressing, all provider types incl. temp-file read+tail+rotation and
  channel/combined/test scripts, freshness mapping + canvas-level
  DataWidget stale-crossing (`(stale)` marker).

M3b interpretation decisions (recorded by the implementing agent):
- **Pending-slot coalescing**: Queue lane-2 coalescing absorbs the new
  message into the PENDING one (keeps the old fn), so latest-value delivery
  posts a fn that reads a per-provider pending slot; coalesced posts just
  overwrite the slot. Append streams (file tail, channel, command-stream,
  append-declared test/combined) get CoalesceMode::None.
- **Error samples are delivered**: failed runs emit an envelope with
  quality error + digest/exit_code metadata (Table 7.5/§7.6.5 Error row
  consumes it), in addition to driving the FSM.
- **Probe path**: each FAILED probe goes FAILED→DEGRADED (`probe`) then
  poll; success → `recovery`/`probe-success`, failure → DEGRADED→FAILED
  (consecutive count stays ≥ max). Probes are pull-mode; push providers
  self-heal through their own periodic sweep/subscription (documented per
  type).
- **`no_sample` PollResult**: a successful-but-empty acquisition (tail
  sweep with no new bytes) counts as source contact (recovers
  DEGRADED/FAILED) but delivers no envelope and touches no last-good.
- **Stale timer**: one-shot at last_good + stale_after, re-armed per good
  sample; READY→STALE only when still stale at firing (guard: last-good
  exists; a never-produced provider never stales, §7.6.5).
- **Event payload spelling**: `provider.state.changed` payload uses
  lowercase state spellings (created/ready/…) while `to_string` keeps
  uppercase spec spellings (matching AppState); reason codes are the
  `provider_reason::*` constants.
- **Timer provider payload** (`{"tick","timestamp_ms"}`) and channel
  record shape (event type/payload/seq/ts_ms/source) are M3b choices — the
  spec pins neither.
- **STOPPING/STOPPED freshness**: with last-good, staleness still
  evaluates ("data frozen, presentation unchanged" = keep showing the
  retained data, stale marking included); without, loading.
- **system provider stubbed**: Table 7.7 lists it core-1.0, but the draft
  spec pins no platform counter surface; the registry entry fails
  construction naming M3c (recorded deviation).
- **Manager observer lifetime**: shutdown() emits final stop transitions
  synchronously through the state observer — observers/subscribers must
  outlive the manager (application-level diagnostics does).
- Torn-down provider scopes stay as inert root-scope children (the M0
  Scope has no remove-child; same caveat as M3a widget scopes).

Historical M3 scope after M3d was M3e; it is now complete through M3e-8.
Still staged beyond that milestone: `system` provider
full platform counter surface (M3c ships minimal loadavg/meminfo),
per-run `PollResult::replace` consumption (M3d bindings honor the declared
merge or the provider kind default, not the per-run flag),
file-13 counter flush.

### M3c — command/process execution + parsers + bounded buffers/backpressure (COMPLETE, 591/591 tests green)

Per docs/specs/06-data-command-sources.md §7.3–7.5 (AVUI-DAT-012…029, 040;
AVUI-RUN-040; Tables 7.9/7.10/7.12/7.15/7.16).

- `runtime/executor.{hpp,cpp}` — `ThreadExecutor` (AVUI-RUN-040): bounded
  worker pool, bounded submission queue that SKIPS + counts on overflow
  (never blocks the poster), throwing tasks contained + counted, drain on
  shutdown; `default_executor_pool_size()` = min(32, 2 × CPUs), ≥ 1
  (DS:DATA-031). The shared default process executor is a weak_ptr-held
  singleton in data/command.cpp.
- `data/exec.{hpp,cpp}` — the §7.3 execution layer. `shlex_split` (POSIX
  rules: single quotes fully literal, double quotes with $ ` " \ newline
  escapes; UNQUOTED `|&;<>()$\`` are syntax errors — AVUI-DAT-012),
  `shlex_quote` ('\'' idiom), `ExecSpec`/`ExecResult`/`ExecOutcome`
  (exited/spawn-failed/timeout/truncated/cancelled), `StderrDisposition`
  capture/log/merge/ignore (never the terminal, AVUI-DAT-015),
  `run_process` (POSIX: pre-fork argv/envp building, parent-side PATH
  resolution for slash-less argv[0], setsid process groups, O_CLOEXEC
  status pipe for exec-failure detection, 10 ms poll() loop, max_output
  8 MiB truncation kill (DS:DATA-011), TERM → kill_grace 2 s → SIGKILL
  against the process GROUP (AVUI-DAT-014), first 2 KiB stderr head
  (DS:DATA-016)). M4i-1 completes the Windows path with suspended creation,
  restricted handle inheritance, kill-on-close Job Objects, UTF-16 argv/env/
  cwd conversion, bounded pipe supervision, and whole-job termination.
  `SandboxHookRegistry` = the §7.3.6 integration point (AVUI-DAT-020):
  registered-hook validation at configure time, hook failure classifies as
  spawn failure; NOT a security guarantee.
- `data/regex_lite.{hpp,cpp}` — `BudgetRegex`: own backtracking VM over
  code points (std::regex can't be interrupted, AVUI-DAT-025). Explicit
  stack + journaled save/progress slots, empty-loop guard, default budget
  250k steps, `budget_exceeded` flag. Literals/`.`, classes, escapes,
  `\b`, `^$` (multiline option), greedy+lazy `*+?{m,n}` (n ≤ 256,
  AST-expanded), `(?:…)`/`(?P<n>…)`/`(?<n>…)` groups, alternation.
- `data/parsers.{hpp,cpp}` — all 11 Table 7.12 parsers (raw, lines,
  columns, csv, tsv, json, jsonl, regex, kv, proc, logfmt), total
  functions (AVUI-DAT-023): every malformed input yields a counted
  `_error` record (`{"_error": msg, "_raw": raw}`) or a run-level error —
  never a throw/abort. `ParserSpec{kind, options, keep_raw}`,
  `RecordParser::create` validates declarations at configure time
  (AVUI-DAT-021). Base: partial-line hold + CRLF strip; finish() always
  runs the tail hook (even empty) so open state (unterminated CSV quote)
  surfaces. Positional fields are `c0..cN`; non-object JSON wraps as
  `{"value": x}`; jsonl blank lines skipped uncounted; csv/tsv are
  incremental quote-state machines (RFC 4180 `excel` dialect only);
  `sanitize_for_parsing()` = text::sanitize (§7.4.1); keep_raw defaults
  true only for raw/lines (DS:DATA-050). Conformance corpus:
  `cpp/tests/data/parsers/parser_corpus.jsonl` (39 cases, committed
  cross-language data file).
- `data/buffers.{hpp,cpp}` — §7.5.1 `RecordBuffer` (default 10 000):
  drop-oldest/drop-newest/block/summarize eviction, dropped/ingested/
  summarized counters (AVUI-DAT-026), monotonic per-record `seq` +
  `find_by_seq` (record identity), `consume_oldest` for block policy.
  Summarize keeps ONE front marker record `{"_summary": true, "count": N,
  "text": "… N older rows"}` holding its original seq; capacity-1
  summarize degenerates to drop-oldest (recorded decision).
- `data/backpressure.{hpp,cpp}` — the Table 7.16 stages that M3c owns:
  `LineBatcher` (stage 1: 512 lines / 50 ms flush, feed/tick/flush +
  counters) and `BindingQueue` (stage 4: depth 64 default, overflow
  coalesce-latest/drop-oldest/pause-upstream; update modes latest-value/
  every-sample/sample-every-N/window; full Counters). Stages 3 (lane-2
  coalescing — M3b manager) and 5 (render cap) are cite-only.
- `data/streaming.{hpp,cpp}` — §7.5.3: `StreamSequencer` (gap detection
  with optional synthetic markers `{"_gap": true, "from", "to",
  "missing"}`; late policies accept-if-newer = append+counted,
  reorder-window = bounded map + contiguous drain, drop-late = counted;
  finish() drains the window), `LineStreamAdapter` (Utf8Decoder +
  sanitize per chunk), `TokenStreamAdapter` (33 ms / 4 KiB frame-cadence
  batching), `EventStreamAdapter` (optional sequence_field through the
  sequencer; non-object events counted malformed).
- `data/redaction.{hpp,cpp}` — AVUI-DAT-040 `Redactor`: built-in
  case-insensitive key substrings (password/passwd/secret/token/api_key/
  apikey/authorization/auth/credential/private_key/access_key/session/
  cookie/passphrase) + extra_keys + explicit secret_values (longest-first),
  recursive JSON redaction (whole sensitive subtree masked),
  `redact_text` for `key=value`/`key: value` spans in stderr heads and
  digests. Command providers redact at the recording boundary.
- `data/command.{hpp,cpp}` — the three real factories (Table 7.7):
  - `CommandProvider` (pull, merge replace, latest-value coalescing):
    runs on the bounded executor via the `ExecFn` seam (production =
    run_process; tests inject synchronous fakes and stay on VirtualClock),
    sanitize+parse+redact worker-side, ONE replace envelope per run.
    Overlap per Table 7.10 with full accounting (skipped/queued/collapsed/
    killed/rebinds/executor-rejects): skip default, queue depth ≤ 1,
    parallel REQUIRES declared max_parallel (else configure-time throw),
    kill cancels via the grace sequence. `interval_from: start` re-arms the
    periodic timer at each firing (the only mode where overlap can occur);
    from-completion keeps M3b semantics. `set_param` (§7.3.3): slots
    substitute as EXACTLY ONE argv element, never re-tokenized
    (AVUI-DAT-016); rebinding cancels in-flight runs and schedules an
    immediate rerun bypassing the overlap policy; missing params are
    run-level binding errors (param_error metadata), never implicit
    empty strings.
  - `CommandStreamProvider` (push, merge append, NEVER coalesces):
    worker-side sanitize → parse → §7.5.1 buffer with block-policy
    cv backpressure to the source; stage-1 batching (512 lines/50 ms);
    one-outstanding-flush-post flag; `StreamShared` shared_ptr state block
    so a worker killing its tree during teardown never UAFs the provider
    (AVUI-DAT-003). Clean-exit restart at interval; failures get
    structured redacted error records + retry/backoff.
  - `SystemProvider` (pull): minimal Linux /proc surface — loadavg
    (`{"load1","load5","load15","runnable","threads","last_pid"}`) and
    meminfo THROUGH the proc parser (format violations = counted `_error`
    records). Non-Linux throws at construction. Deviation carried over
    from M3b: Table 7.7 lists `system` core-1.0 but the spec pins no
    platform counter surface; this is the minimal real implementation.
  - `shell: true` fires a ShellWarningSink startup warning (AVUI-CFG-002
    warning half; validation-time rejection is M4 loader scope) and is
    flagged in run metadata (`shell`, `shell_quoted`).
- Registry (`data/registry.cpp`): `command_spec_from_config` parses
  argv/cmd/shell forms, cwd/env/env_clear/max_output/stderr/
  ok_exit_codes/kill_grace_ms/overlap/max_parallel/sandbox_hook/parser
  (incl. keep_raw extraction); command-stream also parses
  `buffer:{capacity,eviction}`. The three M3b stubs are gone.
- Small additive change (`data/provider.hpp`): `jittered_interval_ms()`/
  `backoff_delay_ms()` moved to protected; new protected
  `poll_timer_slot()` accessor so provider-scheduled timers are covered by
  stop()/cancel_timers.

M3c interpretation decisions (recorded by the implementing agent):
- **shlex metacharacter set**: unquoted `| & ; < > ( ) $ backtick` are
  syntax errors in cmd strings; quoted/escaped they are literal (POSIX).
- **Record shapes**: positional fields `c0..cN`; non-object JSON values
  wrap `{"value": x}`; `_error` records carry `{"_error", "_raw"}`.
- **accept-if-newer** = append + counted (order advisory); gap markers
  still fire for forward jumps under every policy.
- **sample-every-N** keeps the Nth, 2Nth, … pushes (1-based cadence);
  **reordered** counts only records delivered out of the reorder window.
- **JSON integer guards**: declarations and sequence fields accept both
  signed and unsigned JSON integers (in-memory literals build signed,
  parsed JSON builds unsigned) — registry max_output/buffer capacity and
  the EventStreamAdapter sequence field.
- **Exec timing** uses the real steady_clock inside workers (a process
  wall runtime is not virtualizable) while all scheduling stays on the
  injected clock; provider tests use an injected synchronous ExecFn under
  VirtualClock, plus two real-process integration tests under SystemClock.
- **system provider**: minimal /proc surface (loadavg, meminfo) — the
  fuller platform counter API remains pending (deviation carried from M3b).
- Tests: 9 new suites, 91 tests (`test_executor.cpp`,
  `data/test_data_{exec,parsers,regex,buffers,backpressure,streaming,
  redaction,command}.cpp`) incl. the corpus driver
  (`AVUI_PARSER_DATA_DIR` compile definition) and the M3b stub test
  rewritten as `ProcessLayerTypesAreRealFactories`.

### M3d — model layer + binding engine + transform registry (COMPLETE, 646/646 tests green)

Per `docs/specs/06-data-command-sources.md` §7.6 (Tables 7.18–7.20, Schema
7.2; AVUI-DAT-030…039, plus the AVUI-DAT-024 merge half and the
AVUI-DAT-028 binding-queue stage).

- `data/models.{hpp,cpp}` — the model layer (AVUI-DAT-030/031): `Model`
  base with queue-mediated, per-model coalesced change notification on
  lane 2 (standalone registries notify synchronously, for unit tests) and
  the `value_at`/`set_value_at` binding seam; `RecordModel` +
  `MergeOutcome` (Table 7.13: replace/upsert/append as single atomic
  transactions, malformed/key-collision accounting, AVUI-DAT-024); all 8
  Table 7.18 kinds — Scalar (typed + validator), Object, KeyedList (upsert
  replaces in place, buffer order preserved), Selection (cursor/sets with
  pruning against the host KeySource, bounded at 4096), Tree (stable node
  keys, cycle-guarded reparenting), Table (column metadata `ColumnMeta` —
  name/type/width_policy/sortable/filterable — over a §7.5.1 RecordBuffer;
  `RecordBuffer::replace_at` added for in-place upsert preserving record
  seq), Validation (per-field errors + form validity over an object model),
  Stream (append-only bounded buffer, key optional). `ModelRegistry` owns
  models per Application, assigns `avui://app/{app}/model/{id}`, rejects
  duplicate/unaddressable ids, enumerates sorted.
- `data/transforms.{hpp,cpp}` — safe transforms (§7.6.3, AVUI-DAT-035/036,
  D-15): `TransformResult` (errors are values; transforms are total — no
  exceptions), shared_ptr-managed `TransformRegistry` (higher-order
  map/filter resolve nested names through a weak self-ref) with the
  built-in set (to_number, round, scale, clamp, format_fixed, percent,
  format_bytes, format_time, path, coalesce, map, filter, project, not),
  and the restricted value-transform grammar: literals, `value.a[0]` paths,
  comparisons, `and/or/not`, whitelisted functions len/abs/min/max/round/
  startswith/match (`match` runs on the 10k-step BudgetRegex, AVUI-DAT-022).
  Bounds: 512-char source, 64-node parse ceiling, 256-step eval budget —
  overruns are error VALUES routed to the binding error policy. No
  arithmetic operators, no unary minus (negative literals OK), dunder names
  rejected, nothing outside the closed surface parses.
- `data/binding.{hpp,cpp}` — the binding engine (Schema 7.2
  `avui.binding/v1`, AVUI-DAT-032/033/034/037): `BindingDeclaration`
  canonical JSON round-trip; `parse_binding_ref` (`ns:id.path`);
  `resolve_binding()` (side-effect-free shared validation used by both the
  `Binding` ctor and `BindingEngine::validate` — the file-07 pre-terminal
  seam); `Binding` (source subscribe → bounded per-binding `BindingQueue`
  [Table 7.16 stage 4] → lane-2 coalesced pump → path extract → on_null →
  transform chain → type check → target-side validate → assign/merge);
  `PropertyAdapter`/`make_property_adapter<T>` writes through
  `Property<T>::set` so bound assignments mark their invalidation class
  exactly like normal assignment (AVUI-STA-003); `WidgetBindingRegistry`;
  `BindingEngine` per Application — addresses
  `avui://app/{app}/binding/{id}`, DFS cycle detection over (ns:id.path)
  nodes with the dependency path in the diagnostic (AVUI-DAT-033),
  per-binding `ScopeKind::Binding` scopes whose cleanup detaches
  (deterministic teardown), error sink + fail-application boundary
  (default: transition the app to FAILED when the lifecycle permits).
- `data/freshness.{hpp,cpp}` — the M3b provisional `FreshnessAttachment`
  replaced by the REAL binding path: same public API, now a thin wrapper
  constructing a Schema 7.2 `Binding` (provider → widget, freshness-only
  discard sink, owned builtin registry) — all M3b freshness tests run
  through the binding engine unchanged.
- Freshness through bindings (Table 7.20, AVUI-DAT-038/039): provider
  sources with a DataWidget target project loading/normal/stale/degraded/
  error from lifecycle + sample quality; the binding arms a scheduler timer
  at last-good + effective window so a binding-level `stale_after` stales
  the widget even while the provider stays READY.
- §7.6.4 failure policies (AVUI-DAT-034): keep-last-good (marks target
  stale), assign-fallback, mark-target-error (availability ERROR),
  disable-binding (detach after `disable_after` consecutive failures),
  fail-application (error boundary). Silent dropping is forbidden — not a
  schema value, not a default; every failure increments counters and
  records a bounded (32) `BindingErrorRecord` with source location,
  received/expected types, transform name/index, and sample sequence
  (AVUI-DAT-037).

M3d interpretation decisions (recorded by the implementing agent):
- **`disable_after` field name**: §7.6.4 names the disable-binding failure
  count "declared" without fixing a Schema 7.2 field — added
  `disable_after` (default 1) as the extension point.
- **Append-merge auto-upgrade**: a binding declaring merge=append with the
  latest-value default is upgraded to every-sample at construction —
  coalescing would silently collapse record batches (AVUI-DAT-028
  stream/log rule, applied at runtime since the schema default is
  latest-value).
- **pause-upstream**: implemented end to end for providers that advertise
  cooperative flow control. The manager retains one refused sample per
  subscription, pauses acquisition, and retries that exact sample when the
  binding pump frees capacity. Samples already admitted to the provider
  manager before the pause stay in its bounded mailbox; sample fan-out stops
  while paused and resumes in order, so an in-flight burst is not discarded.
  Unsupported provider, model, and widget sources are rejected during binding
  construction instead of silently dropping.
- **Cycle detection granularity**: over ALL bindings at (object, path)
  nodes; two-way/to-source bindings contribute the reverse (write-back)
  edge. A cycle counts only when it spans ≥2 distinct bindings — a single
  two-way binding's own forward+reverse pair is its legitimate flow
  (runtime echo-guarded), not a dependency cycle.
- **Keyed-list append merge** rejected at config time (unique keys make
  append meaningless); upsert onto keyless models and merge onto scalar
  targets are likewise config-time rejections.
- **Path extraction happens once**: provider envelopes extract in
  `deliver()`; model/widget sources push pre-extracted values (observers
  re-read the model at notification time, so coalesced notifications never
  deliver stale state).
- **Schema spellings follow the M3c enums**: update mode `sample-every-N`
  (capital N, Table 7.16 / `update_mode_from_string`).
- **`format_time`**: UTC `strftime` over a milliseconds-since-epoch input;
  **`len`** counts Unicode code points.
- **Bindings deliver on change, not at subscribe** — no initial-value push;
  initialization semantics (if wanted) are M3e's call.
- Tests: 55 new (`data/test_data_models.cpp` 16,
  `data/test_data_transforms.cpp` 9 + committed 44-case corpus
  `data/transforms/transform_corpus.jsonl` via `AVUI_TRANSFORM_DATA_DIR`,
  `data/test_data_binding.cpp` 29 incl. a CommandProvider→jsonl→upsert
  integration test, `golden/test_golden_m3d.cpp` pinning
  `loading…` → `63%` → `(stale)` through a real binding). MCP=ON
  configuration also builds + tests green (647/647 with the smoke test).

### M3e-1 — Label + container widgets + virtualization primitives (COMPLETE, 658/658 tests green)

First practical M3e slice, recovered from the abandoned partial worktree and
reviewed before integration (AVUI-WID-012, AVUI-WID-028…031,
AVUI-REN-004, AVUI-LAY-002).

- `widgets/containers.{hpp,cpp}` — real `Widget` wrappers for the M2c Stack,
  Dock, Overlay, and ScrollLayout policies. Children paint through a
  content-rect sub-painter; ScrollView retains a raw requested offset across
  pre-layout calls and clamps it only after arrangement refreshes the content
  extent. This fixed the abandoned version's lost pre-arrange scroll request.
- `render/canvas.{hpp,cpp}` + `widget/widget.{hpp,cpp}` — `Painter::sub_painter`
  retains the parent coordinate origin while narrowing the clip; dropped-write
  accounting folds back into the parent. `Widget::paint_children` is the
  container override seam. `Painter::clear` now clears a narrowed sub-painter's
  actual clip rather than assuming its origin is `{0,0}`.
- `widgets/text_util.hpp` — shared grapheme-boundary first-line extraction,
  cluster truncation, display-cell measurement, and start/middle/end ellipsis.
- `widgets/virtualization.{hpp,cpp}` — pure visible-range + overscan
  computation, O(visible rows) render-window iteration, stable-key scroll/
  cursor anchoring, and the bounded 4096-key selection set.
- `widgets/label.{hpp,cpp}` — the baseline Label/Text widget: reactive text,
  alignment, grapheme-safe ellipsis and max-length, embedded-newline marker,
  selectable/focusable projection, inspection accessibility name, loop/bounce
  marquee, and reduced-motion static fallback. Marquee ticks are scheduler/
  queue mediated and damage only the content rect.
- `widget/widget_tree.{hpp,cpp}` — scheduler, command-registry, and router
  service seams for M3e widgets, plus content-rect paint invalidation.
  `commands/commands.{hpp,cpp}` adds detachable lifecycle observers so Button
  can track async completion by correlation ID without replacing the registry's
  event sink.
- Tests: 12 new cases across `widgets/test_{containers,label,virtualization}.cpp`
  and `commands/test_commands.cpp`. They cover all four container wrappers,
  scroll clipping and retained offsets, sub-painter clearing/accounting,
  Label Unicode/ellipsis/alignment/property/marquee/reduced-motion behavior,
  observer detach, visible windows, stable-key reanchoring, and selection
  bounds. Default build: 658/658 C++ + 1/1 Python green.

M3e-1 implementation decisions:
- A sub-painter's clip is in canvas coordinates and its origin stays identical
  to its parent. Widgets continue painting in the tree's absolute layout
  coordinates; narrowing the clip never rebases children.
- ScrollView keeps the caller's requested offset separately from the effective
  clamped offset. This preserves scroll-to-before-first-layout and allows a
  request to become reachable after later model growth.
- A Label retains the Scheduler pointer only while its repeating timer is
  armed. This is necessary because WidgetTree detaches `tree()` before the
  queued `on_unmount` hook runs; destructor cancellation plus a weak liveness
  guard covers both pending timers and already-queued ticks.
- `marquee_speed` defaults to 5 cells/s and `marquee_gap` to 2 cells because
  the draft spec names the knobs but pins no defaults.

### M3e-2 — Button + ProgressBar (COMPLETE, 671/671 tests green)

Foundation landed first for AVUI-WID-013/AVUI-EVT-011/012: the event router
now distinguishes the physical release hit from the pointer-capture routing
target (so dragging outside before release never activates), suppresses
Enter/Space repeat activation, and owns the transient `:hover` projection.
`CommandRegistry` widget-local handlers are now detachable by registration ID,
which prevents stale Button handlers after unmount.

- `widgets/button.{hpp,cpp}` — complete baseline Button: reactive text,
  registered command + typed JSON args, default/primary/danger variant tags,
  confirmation prompt, disabled/busy properties, mnemonic stripping and
  underlined mnemonic part, monochrome-safe state glyphs, accessibility
  inspection, and the fixed `widget.activate` convergence command.
- Async commands are tracked through detachable command lifecycle observers by
  command + correlation ID. Pending work projects BUSY and DISABLED, arms the
  configured monotonic warning timer, emits `widget.activated` only after a
  successful bound-command dispatch, and cleans every registration/timer on
  unmount or destruction.
- `ModalConfirmationService` is the runtime seam to the modal Dialog presenter:
  the declarative surface stores prompt text only, cancel has no command side
  effect, acceptance dispatches the snapshotted command/args on the runtime
  queue, and missing/rejecting presenters fail visibly. The concrete visual
  Dialog presenter lands with the catalog's Dialog type; Button itself does
  not fake modality.
- Capability glyph sets now include disabled/unavailable/busy and progress
  fill/track marks with mandatory ASCII fallbacks. `widget.activated` was added
  to the validated event taxonomy because file 05 requires it explicitly.
- Five Button tests cover mnemonic/accessibility painting, Enter/Space/pointer
  exact-once activation, key repeat and pointer-capture drag-out, disabled
  diagnostics, correlated async busy/warnings, confirm cancel/accept, and
  lifecycle detachment.
- `widgets/progress_bar.{hpp,cpp}` — complete baseline data ProgressBar:
  reactive min/max/value/indeterminate/label/formatter/orientation, explicit
  clamp-or-error policy, atomic range changes, registered transform formatting,
  horizontal track/fill/label style parts, capability-aware glyphs, formatted
  visual + accessible range text, and all DataWidget presentation states.
- Zero-span ranges paint an empty track with value text and never divide;
  out-of-range values clamp by default or throw without changing the stored
  value under the error policy. Unknown formatters become visible error values
  and inspector diagnostics; they never execute ad-hoc code.
- Indeterminate motion advances only on 100 ms Scheduler ticks, damages only
  the content rect, pauses for suspension/non-normal data presentation, and
  cancels safely after detach. Reduced motion arms no timer and renders the
  static busy glyph plus `working…` text (AVUI-TXT-007).
- Seven ProgressBar tests include exact headless canvas rows for determinate,
  zero-span, reduced-motion, and loading presentation, plus clamp/error range
  cases, transform formatting/accessibility, visible formatter failure, and
  timer lifecycle.

### M3e-3 — TextInput + focused cursor/privacy (COMPLETE, 684/684 tests green)

- `widgets/text_input.{hpp,cpp}` — complete baseline single-line TextInput:
  reactive value/placeholder/read-only/password/validator/max-length/mode
  properties; grapheme-domain cursor and selection; grapheme-safe insert,
  delete, Home/End, Ctrl+Left/Right word movement, click positioning, and drag
  selection; horizontal cursor keeping; and controlled candidate events versus
  uncontrolled local mutation.
- All eight semantic text commands are registered with typed schemas,
  widget-local enablement predicates, and detachable handlers. Routed text,
  paste, keyboard, pointer, focus, clipboard, submit, and lifecycle paths share
  those commands and injected `ClipboardService` / `TextValidatorRegistry`
  seams. Widget semantic events now have an explicit application-facing sink
  in `WidgetTree` rather than being stamped and discarded.
- Validation resolves registered names only. Missing validators and caught
  exceptions produce the INVALID interaction state, a bounded display-safe
  accessible description, a counted failure, and `text.validation_failed`;
  arbitrary validation code is never deserialized or looked up dynamically.
- Password values use capability-aware mask glyphs and are absent from
  inspection/accessibility content and persistence declarations. Sensitive
  command arguments are redacted at the command recording boundary, with the
  target's dynamic password policy authoritative even if compatible metadata
  was registered first. Router journals likewise retain text/paste event
  metadata while replacing password payloads, and password validation messages
  are fixed rather than trusting validator text that might echo the candidate.
- `Widget::cursor_request` now resolves the focused descendant's local request,
  completing AVUI-REN-014 for nested editors. TextInput requests a clipped bar
  cursor only while focused, editable, visible, enabled, and available.
- Rendering covers placeholder dimming, explicit selection reversal,
  read-only distinction, invalid styling, masked text, wide-grapheme clipping,
  and the declared `cursor`/`selection`/`placeholder`/`invalid` parts.
- Thirteen new tests cover Unicode clusters and max length, routed commands,
  word movement, selection/clipboard, controlled mode, paste bounds, pointer
  drag and horizontal scrolling, validator failure/missing cases, password
  record sweeps, exact canvas rows, read-only/disabled behavior, nested cursor
  ownership, command redaction, and lifecycle detachment. Default build:
  684/684 C++ + 1/1 Python green.

M3e-3 implementation decisions:
- `max_length == 0` means unbounded/default. The draft declares a non-negative
  grapheme bound but no optional representation or default; this preserves an
  unconstrained default while positive values remain exact bounds.
- ASCII word separators/punctuation form runs; non-ASCII graphemes remain in
  word runs. This keeps Ctrl+Left/Right deterministic without splitting
  Unicode clusters while a future UAX #29 word-break table can refine grouping
  without changing the public grapheme-domain cursor API.
- Clipboard and validator operations are injected runtime services. This keeps
  the widget backend-neutral and prevents validator names from becoming an
  arbitrary import/execution surface.

### M3e-4a — TextArea/TextView buffer substrate (COMPLETE, 701/701 tests green)

- `widgets/text_buffer.{hpp,cpp}` is the shared AVUI-WID-015 storage layer for
  the upcoming TextArea and TextView widgets. `TextBuffer` owns a bounded deque
  of stable monotonic line IDs and per-line revisions, retains at most 10,000
  lines by default, reports dropped-line accounting, and hard-truncates a line
  at the specified 64 KiB default with a visible marker and counter.
- Stream input passes through the existing incremental UTF-8 decoder, so split
  code points do not spray replacements. CR, LF, and chunk-split CRLF are
  normalized to line boundaries; incomplete input becomes one replacement on
  `finish_stream`; and binary NUL becomes a visible replacement with explicit
  accounting. A bounded incremental escape filter retains only complete SGR
  sequences for a designated TextView and drops OSC/DCS/non-SGR sequences
  across chunks and embedded newlines, closing the per-line sanitization gap.
- `TextWrapCache` implements the AVUI-TXT-005 none/character/word policies in
  grapheme space, including wide-cluster fallback. Entries are keyed by stable
  line identity + revision under one active wrap/width layout and therefore
  survive unrelated line changes; only line mutation/eviction or an actual
  width/wrap change invalidates relevant cached rows.
- `text/styled_sanitize.{hpp,cpp}` implements the explicit AVUI-TXT-006
  designated-view opt-in. It converts reset/attribute/16-color/indexed/RGB SGR
  into resolved `Style` spans over display-safe bytes, restores base fields on
  reset, and still strips OSC plus every non-SGR escape. TextView can consume
  these spans without teaching Painter or a backend to interpret controls.
- Seventeen focused tests cover split and incomplete UTF-8, NUL, split CRLF,
  truncation, retention and stable IDs, observer detach/change kinds,
  grapheme-safe wrapping, cache invalidation, cross-chunk OSC removal, bounded
  escape filtering, SGR style mapping, hostile-sequence stripping, and closed
  enum spellings. Default build: 701/701 C++ + 1/1 Python green.

M3e-4a implementation decisions:
- SGR-bearing line bytes remain available beside the sanitized plain projection
  so a designated TextView can interpret the opt-in subset; hostile string and
  non-SGR controls are removed before storage. The default and all TextArea
  paths use sanitized text.
- The buffer is deliberately text-specific rather than reusing `RecordBuffer`:
  the latter has JSON-record semantics, while editors/log views require stable
  line anchors, per-line revisions, incremental byte decoding, and wrap-cache
  invalidation at line granularity.
- The substrate commit itself did not reduce the four-widget remaining count;
  TextView is now complete in M3e-4b. TextArea editing is the next consumer,
  followed by ListView/Table and built-in registry/golden integration.

### M3e-4b — TextView (COMPLETE, 710/710 tests green)

- `widgets/text_view.{hpp,cpp}` is the complete read-only AVUI-WID-015 data
  widget. It accepts an injected bounded `TextBuffer`, exposes reactive
  wrap/align/follow/line-number/parse-ANSI/selectable properties, declares the
  stable scroll-anchor and follow persistence fields, and reports the `log`
  accessibility role plus live search counts and buffer accounting.
- Scrolling is anchored by stable line ID + wrapped-row offset. Navigation
  steps through cached rows on demand instead of materializing a global row
  vector, keeping ordinary paint/navigation proportional to the viewport.
  Line/page/document/horizontal commands, keyboard bindings, mouse wheel, and
  wrap cycling converge on the same methods. User scroll-up pauses tail follow;
  reaching the bottom or the explicit command resumes it and emits the exact
  `view.follow_paused` / `view.follow_resumed` semantic events.
- Search is incremental over sanitized text, supports next/previous wraparound,
  reanchors to the matching wrapped row, emits `view.searched`, and is bounded
  at a 1 KiB query and 100,000 retained match records with visible truncation
  accounting. ASCII case-insensitive matching preserves exact non-ASCII UTF-8;
  all stored locations remain in the grapheme domain.
- Rendering covers none/character/word wrapping, left/center/right alignment,
  line-number gutters, no-wrap horizontal scrolling, opt-in SGR style spans,
  ordered literal highlight rules (later colors win on overlap), current/all
  search matches, and drag selection. Paint precedence is base/SGR → ordered
  highlights → search → selection; OSC and non-SGR controls never reach it.
- Selection spans stable line IDs, copies display-safe multiline text through
  the injected clipboard, and is cleared when selection is disabled or the
  Empty presentation state is entered. All DataWidget presentation states are
  available; the widget owns no terminal or file I/O.
- The `model.export` widget-local handler returns a typed `text/plain` command
  result containing the bounded buffer. This supplies useful export semantics
  now without inventing the missing file-13 file-dialog/storage service or
  hard-coding filesystem access into the widget.
- Nine tests cover exact wrapped/numbered/aligned canvases, follow event edges,
  search commands/accessibility, SGR/OSC safety, later-wins highlights through
  the real style engine, multiline pointer selection/clipboard, export/wrap
  command lifecycle, distinct presentation placeholders, and cache
  invalidation. Default build: 710/710 C++ + 1/1 Python green.

### M3e-4c — Stable multiline edit substrate (COMPLETE, 713/713 tests green)

- `TextBuffer::replace` performs sanitized grapheme-domain range replacement
  across one or many lines. It preserves the identity and revision of every
  unaffected line, mutates the retained first line in place, assigns monotonic
  IDs to inserted lines, reports erased/inserted line events individually for
  precise wrap-cache invalidation, and returns the stable insertion-end point.
- Replacement text goes through the same incremental UTF-8, NUL, escape,
  max-line, and max-lines policy as streamed text. Decode, truncation, and
  retention counters are propagated; a cursor whose inserted line is evicted
  by an intentionally tiny retention bound is reanchored to the first retained
  line rather than becoming dangling.
- TextView now invalidates a removed line's cache entry and normalizes its
  stable top anchor when a shared buffer is edited structurally. Three tests
  cover combining/emoji replacement with unaffected revisions, multiline
  insert/erase event order and IDs, and hostile/overlong paste under retention.
  Default build: 713/713 C++ + 1/1 Python green.

### M3e-4d — TextArea (COMPLETE, 723/723 tests green)

- `widgets/text_area.{hpp,cpp}` is the complete editable half of
  AVUI-WID-015. It is deliberately a plain `Widget`, not a `DataWidget`, and
  owns the EDITING/selecting interaction projections, injected bounded buffer,
  reactive wrap/align/line-number/selectable properties, stable scroll-anchor
  persistence declaration, `textbox` multiline accessibility semantics, and
  one focused descendant cursor request.
- Insert, Enter, multiline paste, backward/forward delete (including line
  joins), cut/copy, select-all, pointer drag, and replacement all converge on
  `TextBuffer::replace`. Cursor and selection points are stable line IDs plus
  grapheme indices; combining sequences, emoji, wide clusters, and newlines are
  never split. Successful user edits emit `text.changed` with the resulting
  value, stable cursor point, and visible retention/truncation accounting.
- Left/right navigation crosses logical line boundaries. Up/down and page
  movement traverse visual wrapped rows while retaining a preferred display
  cell; line/document Home/End, mouse wheel viewport scrolling, no-wrap
  horizontal keeping, and cursor visibility share the same on-demand anchor
  traversal as TextView. Navigation work is explicitly bounded, with extreme
  deltas converging on document edges.
- Rendering provides none/char/word wrapping, all three alignments, line-number
  gutters, ordered later-wins highlights, search/current-match styles,
  selection reversal, and horizontal clipping. TextArea never opts into SGR;
  its buffer projection is display-safe and OSC/non-SGR input is already gone.
- The command surface includes shared text insert/delete/move/select/clipboard,
  visual-line/page/boundary commands, all view scroll/search/wrap commands, and
  typed `text/plain` model export. Metadata schemas intentionally match
  TextInput/TextView where IDs overlap, so any mounting order is valid; local
  handlers detach on unmount.
- Ten tests cover grapheme/multiline replacement and stable unaffected IDs,
  routed keys and exact `text.changed` events, preferred-cell visual/page
  movement, cross-line pointer cut/paste, exact wrap/number/alignment/selection
  canvases, search/export/accessibility, focused cursor placement, line-local
  wrap invalidation, disabled/lifecycle behavior, and hostile overlong paste.
  Default build: 723/723 C++ + 1/1 Python green.

M3e-4d implementation decisions:
- `parse_ansi` and tail `follow` remain TextView-only: the catalog calls
  SGR parsing an opt-in for designated views and describes FOLLOWING as a view
  state. TextArea shares wrap/alignment/highlight/selection but always edits
  the sanitized plain projection.
- Search uses the same bounded literal, ASCII-case-folded/non-ASCII-exact
  semantics as TextView and selects the current match, which makes the result
  immediately editable without a second cursor model.

### M3e-5 — ListView (COMPLETE, 733/733 tests green)

- `widgets/list_view.{hpp,cpp}` implements AVUI-WID-017 over an injected
  `KeyedListModel`. Filter and sort produce a separate model-index vector and
  never mutate the model; cursor, scroll anchor, and selection use the existing
  stable-key virtualization primitives, so surviving identities persist across
  filter/sort/replacement while removed model keys are pruned.
- Reactive properties cover selection none/single/multi, sort
  none/asc/desc/natural, bounded filter query/mode/case, count footer, empty
  text, and registered item renderer name. Natural comparison walks decoded
  Unicode code points, compares ASCII digit runs numerically (including stable
  leading-zero ties), and uses stable sort for equal labels.
- Substring, fuzzy-subsequence, and budgeted-regex filters are supported.
  Smart case is sensitive only when the query contains ASCII uppercase; the
  insensitive path folds ASCII while leaving non-ASCII UTF-8 exact. Regex
  folding preserves escaped classes such as `\D` rather than changing their
  semantics. Compile errors enter the visible Error presentation state and are
  returned by the `list.filter` command, never thrown through the event path.
- `ItemRendererRegistry` and its `WidgetTree` injection seam resolve named
  record-to-text functions only. Missing/throwing renderers produce visible,
  bounded error text and presentation diagnostics. With no filter/sort,
  rebuilding uses `iota` and does not invoke renderers; paint invokes them for
  viewport rows only (100,000-row test: exactly five calls for five rows).
- Cursor movement never selects. Space toggles selection, pointer click moves
  and selects per mode, Enter activates, and type-ahead prefix navigation wraps
  from the current cursor and resets on a 1-second monotonic Scheduler timer.
  Exact selection/filter/activation semantic events are in the closed event
  taxonomy; all handlers and pending timers detach on unmount.
- Paint is O(visible rows), with cursor/selected/match/count style parts,
  ellipsis, optional logical/total count, and all DataWidget presentation
  states. Accessibility exposes only the visible option fragments but gives
  each its position and set size from the full filtered logical vector. Export
  returns the currently filtered/sorted records as typed JSON command data.
- Ten tests cover natural Unicode/digit sorting and all filter modes, cursor vs
  stable-key selection across filters/model removals, keyboard/pointer/events,
  deterministic type-ahead timing, exact canvas/state styles, 100,000-row
  virtualization, registered/missing renderers, view-order export/lifecycle,
  logical accessibility positions, and distinct Empty/Loading states. Default
  build: 733/733 C++ + 1/1 Python green.

### M3e-6 — Table (COMPLETE, 744/744 tests green)

- `widgets/table.{hpp,cpp}` implements AVUI-WID-020/021 over an injected
  `TableModel`. Widget-facing `TableColumnSpec` records add stable keys,
  headers, typed formatting, hidden/sort/filter flags, min/max bounds,
  missing-cell text, and registered cell-renderer names on top of the model's
  `ColumnMeta` defaults. Column order and widths, sort descriptors, and stable
  selection keys are declared for persistence; snapshot mechanics remain with
  the still-undrafted file 13.
- Width resolution removes hidden columns, assigns fixed and percent widths
  against the original content width, samples auto widths from visible rows
  plus a deterministic uniform filtered-row sample capped at 1,000 by default,
  and uses the shared integer distribution for `fr`/`fill`. Over-constraint
  shrinks the widest eligible column one cell at a time down to its minimum
  through a bounded priority queue, then exposes horizontal scrolling with
  leading pinned columns on a separate frozen canvas region. Auto widths are
  sticky: they recompute on geometry change, explicit `table.autowidth`, or a
  120 ms monotonic debounce after visible content exceeds width plus slack.
- Global and per-column filters are AND-combined. Substring filtering is
  display-safe and ASCII-insensitive; regex filtering supports the catalog's
  leading `!` negation, compile diagnostics, a bounded uniform hostile-pattern
  probe, and a 50,000-step per-row budget. A slow or invalid expression aborts
  to a visible Error state rather than escaping through routing or freezing in
  an unbounded regex engine.
- Stable multi-key sorting supports per-key asc/desc and nulls-first/last.
  Mounted sorts publish the `SORTING` interaction state, keep the unsorted
  filtered vector usable, and defer the stable index-vector computation to a
  coalesced provider-lane task; `table.sort` reports Pending until that task
  completes. New model/filter/sort generations supersede stale work without
  applying it. Row and cell selections remain addressed by row/column keys
  across the resulting reorder.
- Selection modes are none/row/multi-row/cell with distinct two-dimensional
  cursor state. Arrow/page/home/end navigation, Space selection, Enter cell
  activation, horizontal/vertical wheel input, body clicks, header sort
  cycling, and separator drag resize converge on registered commands or the
  same state methods. The four table semantic events are part of the closed
  runtime taxonomy, and command/router/timer work detaches safely on unmount.
- Paint is O(viewport rows x painted columns), including pinned clipping,
  header/sort badges, optional vertical grid, zebra/cursor/selection parts,
  restricted data-only conditional styles, counts, ellipsis, and full
  DataWidget presentation states. `ItemRendererRegistry` supplies registered
  row renderers (record input) and cell renderers (bounded
  `{record,column,value}` input). Missing values use the declared placeholder;
  type/renderer failures stay localized to a styled `!` cell; surplus object
  fields are ignored or surfaced as a bounded count.
- Accessibility exposes grid, column-header, row, and cell semantics for only
  viewport fragments while retaining logical row positions/set size, sort
  direction, selection/cursor state, localized cell errors, and filter counts.
  `model.export` returns the current filtered/sorted records and visible column
  keys as typed JSON command data, with no widget-owned file I/O.
- Eleven tests cover exact header/grid/selection canvases; stable multi-key
  sort and null policy; global/per-column/negated-regex filtering; 2-D routed
  input, semantic events, and pointer resize; 1,000-row sampled sticky widths
  and debounce; widest-first minima plus pinned scrolling; 100,000-row
  viewport-only renderer invocation; missing/extra/type-error locality and
  restricted styles; async command sort, export, and lifecycle detachment;
  logical accessibility; and distinct Empty/Loading states. Default build:
  744/744 C++ + 1/1 Python green.

M3e-6 implementation decisions:
- A malformed replace/append row without its declared row key is still
  rendered and receives a buffer-sequence surrogate `{"$seq": N}` for local
  cursor/selection anchoring. Valid rows always use the declared `row_key`;
  the surrogate is never written back to the model or exported.
- The existing registered record-to-text service is reused instead of adding
  an executable renderer surface. Cell renderers receive a fixed JSON context;
  declarative configuration still names registered functions only.
- Mounted sorting copies only the requested sort keys into an immutable
  snapshot on the writer, computes the stable index on a process-shared bounded
  worker, then returns generation-guarded completion through provider lane 2.
  Input/lifecycle work remains responsive while `SORTING` is visible; a full
  worker queue reports `sort_error` and preserves the unsorted index instead of
  falling back to CPU-heavy writer execution. Unmounted tables retain the
  deterministic inline path for inert library use.

### M3e-7 — Built-in registry + baseline golden integration (COMPLETE, 748/748 tests green)

- `widgets/builtins.{hpp,cpp}` atomically preflights and registers the complete
  core set of 12 stable external names: the eight baseline widgets plus Stack,
  Dock, Overlay, and ScrollView. Each registration has origin `core`, state
  version 1, exact public type spelling, and the stable
  `avui.widget/<name>.config/v1` schema ID.
- `WidgetRegistration` now supports a config-aware factory alongside the
  existing zero-argument factory from the custom-widget sketch. Both
  `WidgetRegistry::create(name, config)` and legacy prototype construction are
  supported. Registry-created widgets preserve the loader-validated ID, tags,
  constraints, and explicit configuration; prototype IDs are deterministic
  `<name>-prototype` values. `register_widget<T>` selects a `WidgetConfig`
  constructor when available and remains source-compatible with
  default-constructible custom widgets.
- Declaratively constructed ListView and Table instances own safe empty model
  defaults while their existing injected-model constructors remain unchanged.
  Their default model IDs derive from the widget ID; ListView uses an `id`
  keyed list and Table begins with an `id` key/column. Applications may mutate
  these owned models through the same public model APIs.
- `golden/test_golden_m3e.cpp` builds a real Stack and all eight baseline
  children exclusively through the built-in registry, gives each
  representative content (including owned list/table rows), and sends the
  tree through WidgetTree, LayoutEngine, StyleEngine, FramePipeline, and the
  Headless backend. The committed `m3e_baseline_widgets.jsonl` fixture pins the
  resulting display list.
- Registry coverage verifies all names/metadata/type spellings, configured and
  zero-argument construction, owned collection models, and conflict preflight
  atomicity. The golden is regenerated only with `AVUI_UPDATE_GOLDEN=1` and
  passes normally from the checked-in fixture. The warning-free full gate is
  748/748 C++ + 1/1 Python green; `git diff --check` and the terminal-API sweep
  also pass.

### M3e-8 — Overlay-stack composition (COMPLETE, 756/756 tests green; M3 COMPLETE)

- `render::Canvas` now tracks a bounded, nonsemantic touched-cell mask beside
  its resolved cells. Fresh overlay cells are transparent at composition time;
  explicit blanks are opaque, and wide-cell writes/anti-ghost clearing mark
  the complete footprint. The sideband mask is deliberately excluded from
  Canvas equality and DisplayList serialization, so committed frames remain
  fully resolved and opaque (AVUI-REN-013).
- `FramePipeline` exposes owned and non-owning overlay mounts with
  `OverlayOptions`. Stage 5 paints each overlay into a private Canvas; stage 6
  composes them low-to-high. Modal entries merge a configurable dim style over
  every lower layer before painting their content. Multiple independent roots
  receive viewport measure/arrange even when a base LayoutEngine root is
  configured.
- Nonmodal close damage uses the last touched bounding rect; modal close
  promotes the viewport because dimming affected every lower cell. Pending
  non-owning unmounts retain pointer identity as well as ID, so replacing a
  root with a new same-ID instance before the frame boundary cannot erase the
  replacement.
- Unmounting the Paintable that owns the configured `layout_root` now clears
  the pipeline's layout engine/root pointers synchronously. This is required
  for non-owning WidgetTree teardown: the structural frame that removes the
  root must not run layout through a widget whose owner has already gone away.
- Cursor and title resolution runs after composition: highest unobscured
  overlay wins, then the base view; a modal or explicitly covered cell blocks
  lower cursor requests, and requests are viewport/capability gated
  (AVUI-REN-014). `WidgetTree` keeps `events::Router` roots synchronized to the
  same base-first, overlays-low-to-high order after mount, unmount, reparent,
  and teardown, preserving topmost-first pointer hit testing (AVUI-EVT-010).
  Tree destruction also drops every non-owning pipeline root before widget
  ownership disappears, so later frame passes cannot retain dangling nodes.
- `golden/test_golden_overlays.cpp` and `golden/data/overlay_stack.jsonl` pin
  four frames: base plus notice, modal panel open, modal close restoration,
  and notice close restoration. Unit/integration coverage also pins explicit
  transparency, wide footprints, exact close damage, cursor/title precedence,
  same-ID replacement, and automatic router ordering.
- Modal rendering and focus trapping remain intentionally separate seams: a
  dialog/presenter mounts the overlay and coordinates the existing
  `FocusManager` scope push/pop, since default focus and outside-dismiss policy
  are interaction concerns rather than render options.
- Final gate: warning-free build, 756/756 C++ + 1/1 Python green,
  `git diff --check` clean, and no terminal APIs in `avui_core`.

### M4a-1 — Safe declarative source front end (COMPLETE, 767/767 tests green; M4 ACTIVE)

- `config/source.{hpp,cpp}` implements Table 8.8 stages 1-2 as a shared C++
  entry point for later `run`, `validate`, `inspect`, normalization, and
  reload paths. YAML 1.2 and JSON produce the same `nlohmann::json`-compatible
  abstract model (AVUI-CFG-003); every converted node records file/line/column
  provenance under an RFC 6901 object path.
- The parser uses yaml-cpp only for syntax and source marks. AVUI performs its
  own YAML 1.2 core-scalar conversion, so YAML 1.1 legacy booleans such as
  `yes`/`ON` stay strings; quoted scalars keep string type; decimal/hex/octal,
  finite floats, booleans, and nulls are typed deterministically. Explicit
  core tags with invalid values and non-finite numbers are rejected.
- Safe-loader rules are enforced before structural validation: exactly one
  document, scalar string mapping keys, no duplicates, no language-native or
  arbitrary custom tags, and a closed custom tag set containing only sequence
  `!append` (recorded as composition metadata, absent from the data model).
  This is data conversion only and cannot instantiate or execute content
  (AVUI-CFG-005/028).
- Source parsing is bounded at the registered include ceilings: 16 MiB,
  100,000 nodes, and depth 32 by default. File-read faults are distinguished
  from content failures for the stable CLI exit-code mapping. Diagnostics have
  stable code/severity/message/location/object-path/suggestion JSON fields.
- Stage 2 requires exact `schema: avui.app/v1`; missing, mistyped, nonmapping,
  empty, and multi-document inputs are never inferred (AVUI-CFG-004). Eleven
  focused tests pin serialization parity, YAML 1.2 typing, tag hostility,
  duplicates, provenance escaping, bounds, diagnostics, and I/O separation.
- M4a-2 subsequently completed local-file composition and interpolation.
  Package/lockfile composition remains staged with M5; generated structural
  schema/profile/lint artifacts and C++ stages 5-9 subsequently landed.
  Stage 10 subsequently landed in M4d-2. Python behavioral parity, the stable
  CLI command set, and real backends remain open in M4.

### M4a-2 — Local include composition + interpolation (COMPLETE, 778/778 tests green; M4 ACTIVE)

- `config/composition.{hpp,cpp}` implements the local/offline portion of Table
  8.8 stages 3-4. `load_composed_app()` loads relative and `file:` imports
  under explicit roots, detects cycles with the full canonical path and import
  sites, preserves source provenance across expansion, and enforces independent
  per-document parser bounds plus whole-graph defaults of depth 32, 100,000
  nodes, and 16 MiB (AVUI-CFG-016/017/027). Absolute/root-escaping and network
  sources are rejected; `pkg:` imports produce a stable diagnostic until the
  manifest/lockfile resolver lands with config packages in M5.
- Import aliases namespace provider/model/transform/command/view declarations,
  widget and binding IDs, theme names, and matching closed-prefix references.
  Mappings deep-merge, scalar values replace, sequences replace, and an overlay
  sequence tagged `!append` concatenates at either an import or root overlay
  boundary. Shape mismatches are accumulated diagnostics naming both source
  locations (AVUI-CFG-018).
- Stage 4 recognizes only `${env:}`, `${file:}`, `${arg:}`, `${cfg:}`, and
  `${secret:}`. Whole-scalar substitutions preserve JSON type, embedded values
  stringify deterministically, env/arg `:-` defaults are supported, and values
  are never recursively interpolated. `${cfg:}` references resolve as a DAG
  with the full object-path cycle reported. UTF-8 file reads are relative to
  the node's originating document, confined to configured roots, and capped at
  64 KiB by default (AVUI-CFG-019).
- Secret expressions remain exact opaque references and are tracked by object
  path, including through `${cfg:}` copies; no provider is invoked and no
  secret value enters diagnostics or normalization data (AVUI-CFG-020).
  Structured interpolation values receive complete inherited provenance so
  later schema diagnostics can still identify their authoring expression.
- `Diagnostic` JSON now includes `import_chain`; `SourceDocument` retains
  import-chain, secret-path, byte, and node metadata and falls back to nearest
  ancestor metadata for generated descendant paths. Source input is rejected
  if it is not strict UTF-8 before yaml-cpp conversion.
- Ten composition tests cover alias/reference rewriting, provenance, replace
  and append overlays, mismatch locations, include cycles and bounds, closed
  roots/sources, typed/nonrecursive interpolation, cfg cycles, origin-relative
  files, secret preservation, and accumulated faults. Together with the 12
  source tests, the warning-free full gate is 778/778 C++ + 1/1 Python green.
- The generated structural/profile/lint artifacts and C++ stages 5-10
  subsequently landed in M4b/M4c/M4d. The stable CLI must consume this single
  pipeline rather than growing a second parser path.

### M4b-1 — Generated schema + structural validation (COMPLETE, 786/786 tests green; M4 ACTIVE)

- `scripts/generate_config_schema.py` is the data-model source for the
  `avui.app/v1` Draft 2020-12 JSON Schema (AVUI-CFG-003). It deterministically
  publishes byte-identical artifacts to `schemas/` and the `avui.schemas`
  Python package; `--check` is the generation-drift gate. The artifact is
  schema-valid and currently contains 14 reusable `$defs` covering the closed
  top-level model, declarations, recursive widget tree, and extension keys.
- CMake embeds that exact artifact into `avui_core` at configure time, so
  installed/embedded C++ consumers need no source-tree data path.
  `config/schema.{hpp,cpp}` exposes the artifact and implements Table 8.8 stage
  5 over the include-expanded/interpolated `SourceDocument`: types, required
  keys, constants/enums, numeric/string/array bounds, patterns, unique arrays,
  recursive properties, declaration-name validation, and closed unknown keys.
- Structural diagnostics retain object paths, nearest-node provenance, and
  import chains. Unknown keys include edit-distance suggestions and may be
  downgraded only by `settings.unknown_keys: warn`; strict mode overrides that
  document policy. Accumulation is capped (default 256 plus one stable limit
  diagnostic) for hostile inputs (AVUI-CFG-014/027/028).
- Widget stage-5 shape validates the common `type`/`id`/`children`/`slots`
  contract while deliberately leaving registered per-widget properties open.
  Registry-owned type schemas, profile availability, and declared-slot rules
  belong to stages 6-7; type/profile/slot resolution subsequently landed in
  M4b-2 (AVUI-CFG-008/010).
- `python/avui/config_schema.py` publishes the same packaged artifact and the
  Python tests validate generation drift and Draft 2020-12 correctness. This
  is artifact parity only: a Python behavioral validator plus a shared
  valid/invalid diagnostic corpus are still required before claiming full
  AVUI-CFG-006 loader parity.
- Eight C++ schema tests cover artifact identity, the normative worked model,
  accumulated keyword failures, declaration/property-name checks, unknown-key
  suggestions and policy, recursive widget shape, included-file provenance,
  and the diagnostic ceiling. Final gate: warning-free build, 786/786 C++ +
  3/3 Python green, generated outputs byte-identical, generator/packaging lint
  clean, and `git diff --check` clean.

### M4b-2 — Profiles + registry/reference validation (COMPLETE, 800/800 tests green; M4 ACTIVE)

- The data-model generator now also publishes byte-identical
  `avui.profiles/v1` artifacts in `schemas/` and `avui.schemas`, embedded with
  the application schema in C++ (AVUI-CFG-024). The exact six profiles form
  single-inheritance trees rooted at `embedded-minimal`; widget/provider
  allowlists are explicit (no wildcard), every listed capability resolves to
  `granted`, `denied`, or `allowlisted`, and Python tests prove closed names,
  valid parents, acyclic inheritance, and artifact identity.
- Capability entries are the conservative schema-facing surface pinned by
  file 07. Values whose detailed runtime authority belongs to missing spec
  file 14 remain denied or allowlisted rather than being silently granted.
  The later stage-9 implementation must consume this artifact and explicit
  trust grants; it must not invent a second profile table.
- `config/validation.{hpp,cpp}` implements Table 8.8 stages 6–7. Its immutable
  `DeclarativeCatalog` is populated from the actual built-in widget names,
  provider registry, model/parser sets, transform registry, implemented widget
  command metadata, and container composition metadata. Applications can add
  already-registered metadata for custom types/plugins; validation never runs
  factories, imports modules, loads plugins, starts providers, or touches a
  terminal (AVUI-CFG-010/024/027/028).
- Stage 6 rejects unregistered widget/provider/model/parser types, serialized
  `callable` providers, profile-denied types, unknown plugin metadata, and
  transform entries that are neither registered/named nor accepted by the
  existing bounded restricted grammar. A CLI profile override is applied at
  validation time without mutating the document.
- Stage 7 constructs one symbol table for provider/model/widget/command/theme/
  transform namespaces after includes, with document commands taking
  precedence over built-in command metadata. It accumulates dangling
  references, duplicate widget/theme identities, invalid children, and
  undeclared slots with provenance-aware diagnostics (AVUI-CFG-008/009).
  Reference interpretation is limited to declared reference-bearing fields;
  arbitrary metadata, provider values, command args, widget text, and `x-`
  extension subtrees remain opaque data (AVUI-CFG-015).
- `load_resolved_app()` is the single stages-1–7 entry point and continues
  through parseable structural errors to accumulate later-stage diagnostics.
  Thirteen tests cover catalog derivation, profile decisions/override, inert
  plugin metadata injection, hostile transforms, all reference namespaces,
  literal/extension isolation, duplicate/tree/slot errors, bounds, and
  end-to-end stage accumulation. Final gate: warning-free build, 800/800 C++
  + 4/4 Python green, generated outputs byte-identical, lint and
  `git diff --check` clean.
- Stages 8-10 subsequently landed in M4c-1/M4c-2/M4d-2. Registry-specific
  widget configuration schemas/default materialization landed in M4d-1/2;
  the common stage-5 tree intentionally remains open for registered
  properties, which stage 10 validates against the selected immutable catalog.

### M4c-1 — Generated lint catalog + semantic validation (COMPLETE, 812/812 tests green; M4 ACTIVE)

- The generator now publishes the exact closed nine-entry `avui.lints/v1`
  catalog from Schema 8.3 to `schemas/` and `avui.schemas`; CMake embeds it
  beside the app schema and profile matrix (AVUI-CFG-031). C++ diagnostics
  obtain default severity, message template, and remediation from this
  artifact. Python verifies artifact identity, unique/closed IDs, and the
  closed severity set.
- `validate_app_semantics()` implements Table 8.8 stage 8. Per-document
  suppression accepts only catalog IDs at `settings.lint.disable`; unknown
  IDs are stable semantic errors. `--strict` promotion is represented by the
  option that changes only `error-leaning` catalog warnings into errors.
- Implemented lint rules cover unused providers, definitely overlapping
  duplicate hotkeys (including conservative overlap unless distinct values of
  one orthogonal state dimension prove disjoint), views with no focusable
  widget, document command chains that never reach registered handler
  metadata, bound providers without any effective stale policy, shell command
  providers, table widgets bound to models without stable keys, and likely
  inline credentials. Inline-secret linting ignores `x-` subtrees and paths
  already marked as `${secret:}` interpolation. The unreachable-widget entry
  is published but is vacuous for the current document model because widgets
  can only be declared beneath a view root; stage 10 must apply it if a custom
  construction-plan source can introduce detached nodes.
- Hard cross-node checks cover unique binding IDs, mutually exclusive and
  non-empty command execution forms, safe `cmd` shlex validation, bounded
  parallel overlap, minimum combined-provider inputs, fallback/update/upsert
  binding dependencies, exclusive view `children`/`slots`, and the one-child
  ScrollView invariant. Structurally invalid fields are skipped safely so
  stage-8 accumulation cannot crash after stage-5 defects.
- `load_semantically_validated_app()` is the inert stages-1–8 entry point.
  Eleven semantic tests plus the artifact test cover strict/suppression
  behavior, severity, usage/staleness, hotkey scope, command-chain cycles,
  execution forms/tokenization, binding dependencies, table keys, secret
  marking/extension opacity, unknown suppressions, tree composition, and
  malformed preceding-stage values. Final gate: warning-free build, 812/812
  C++ + 5/5 Python green, generator drift/lint and `git diff --check` clean.
- Stages 9-10 subsequently landed in M4c-2/M4d-2, including registered widget
  defaults/property schemas and post-build graph invariants.

### M4c-2 — Security/capability validation (COMPLETE, 828/828 tests green; M4 ACTIVE)

- `config/security.cpp` implements Table 8.8 stage 9 without constructing or
  invoking any declared facility (AVUI-CFG-001/002/025–028, AVUI-CLI-009/013).
  `load_security_validated_app()` is now the single inert stages-1–9 file
  entry point and continues the established accumulate-while-parseable model.
- `SecurityClassification` reports a deterministic executable-artifact flag
  plus required and requested capability sets. Any non-empty document command
  map or `command`/`command-stream` provider marks the artifact executable;
  command declarations do not imply OS process authority, while process
  providers do require `process.execute`. HTTP, plugin, secret-reference, and
  enabled control declarations map to the exact capability keys published by
  `avui.profiles/v1`.
- `settings.capabilities` are requests only and can never self-grant. Profile
  decisions come exclusively from the generated matrix (including CLI-style
  profile override); `allowlisted` features under trusted posture require an
  externally injected exact grant. Inspect-only tooling may classify and
  validate inert process/network/plugin metadata without granting execution;
  explicit shell and enabled MCP/AHP blocks still require trusted document
  posture. Restricted posture rejects process, shell, network, plugin, and
  control declarations.
- `shell: true` is independently rejected by `no_shell`, a profile denial,
  inspect-only/restricted stance, missing trusted grants, or an originating
  source file that is not solely owner-controlled. Each loaded real source
  receives a warning when it is not owned by the invoker or is group/world
  writable; POSIX ownership/mode checks compile to a safe no-op on platforms
  without those APIs. The validator never spawns a process.
- Provider `path`/`cwd`, theme path, persistence path, and plugin path are
  resolved relative to the declaring source and confined to injected roots;
  the file entry point defaults the root to the root config's parent. Secret
  paths stay opaque. Existing plugin paths that are group/world writable are
  hard errors. Package import capability handling remains staged with M5's
  manifest/lockfile resolver, and detailed runtime authority remains owned by
  missing spec file 14 rather than being invented here.
- `stream-socket` uses the only currently published network gate
  (`network.http`) until spec file 14 defines a separate IPC/network
  capability. No current schema field represents control-plane-only content,
  so AVUI-CLI-013's matching-enable-block rule is vacuous until file 10 adds
  that declarative surface; enabled adapters and their listed capabilities are
  enforced now.
- Sixteen focused tests pin stance spellings, deterministic classification,
  inspect-only non-execution, restricted/trusted matrices, attributable grants,
  request non-escalation, unknown/denied and plugin capabilities, control
  enablement, shell gates, root traversal, source/plugin permissions,
  malformed-node safety, one profile override across stages, and end-to-end
  stages 1–9. Final gate: warning-free build, 828/828 C++ + 5/5 Python green,
  and `git diff --check` clean.

### M4d-1 — Registered widget config schemas (COMPLETE, 831/831 tests green; M4 ACTIVE)

- Every core `WidgetRegistration` now carries its actual self-contained Draft
  2020-12 config-schema document beside the already-stable
  `avui.widget/<type>.config/v1` identifier (AVUI-WID-001/011/032). Registry
  admission rejects a present schema whose `$id` does not exactly match the
  registered identifier; in-code-only registrations may remain schema-less,
  while stage 10 will reject them if a declarative document selects them.
- The 12 built-in schemas close type-specific keys, preserve `x-` extension
  keys, pin enums/ranges and effective defaults, and cover the four mandatory
  containers plus all eight baseline widgets. They include the implemented
  property surface and spec-declared data/model/buffer/renderer/layout seams;
  runtime construction consumes the same registration metadata rather than a
  validator-only duplicate table.
- `validate_schema_fragment()` refactors the existing bounded structural
  validator so registered widget schemas get identical stable diagnostics,
  edit-distance suggestions, strict unknown-key policy, provenance, import
  chains, and diagnostic ceilings. JSON-Schema numeric exclusive bounds are
  now supported for positive widget properties such as marquee speed.
- `DeclarativeCatalog` snapshots the schema documents from a temporary typed
  built-in registry without calling any widget factory. Three focused tests
  cover schema-ID integrity/completeness, catalog derivation, and fragment
  enum/range/unknown-key diagnostics with source locations. Full gate:
  warning-free build and 831/831 C++ tests green (Python remains 5/5 from the
  stage-9 full gate).
- M4d-2 subsequently materialized these schemas into the complete inert stage-
  10 construction plan and post-build invariant checks described below.

### M4d-2 — Construction plan + post-build invariants (COMPLETE, 844/844 tests green; M4 ACTIVE)

- `config/construction.cpp` and the public `ConstructionPlan`/
  `ConstructionResult` API implement Table 8.8 stage 10. The deterministic
  JSON-compatible plan contains the effective application/profile/settings,
  complete inert provider/model/transform/binding/command/keymap/theme/
  persistence/control/plugin declarations, preserved top-level `x-`
  extensions, dependency orders, view roots/focus entries, and a flat
  preorder widget plan with parent/relation/object-path/source metadata and
  fully materialized registered widget defaults (AVUI-CFG-027–029).
- `load_fully_validated_app()` is the single stages-1–10 file entry point. It
  preserves accumulated diagnostics wherever parsing succeeds, applies one
  profile override across registry/security/construction, and uses the
  `RegistryValidationOptions` catalog as the one immutable metadata snapshot
  for registry, semantic, and construction checks. Direct plan callers may
  inject a catalog through `ConstructionPlanOptions`.
- Post-build checks reject registered declarative widget types without a
  config schema, invalid type-specific config fragments, explicit focus
  targets outside their view or lacking focus eligibility, combined-provider
  dependency cycles, model-host cycles, and exact widget binding properties
  whose read/write direction is unsupported. Binding cycle detection mirrors
  the runtime graph rule: a single two-way binding's two flows are legal, but
  a cycle involving at least two binding IDs is rejected (AVUI-DAT-033).
  Progress range/clamp invariants and per-child container vector cardinality
  are also checked before runtime construction.
- Built-in widget schemas now publish `x-avui-binding: read-write|write`
  metadata on their supported property surfaces. Construction reads this
  already-registered metadata and never probes a factory or runtime instance.
  Provider/model ordering is deterministic and dependency-first; widget
  traversal is document/preorder; commands are lexicographically ordered and
  themes/bindings retain declaration order.
- Stage 10 remains deliberately inert: it creates no `Application`, widget,
  provider, model, backend, or plugin object; performs no terminal I/O; loads
  no plugin; and executes no declaration. A focused acceptance test supplies
  a real `/usr/bin/touch` command provider and proves the marker is absent
  after the complete loader returns (AVUI-CFG-025/028).
- Thirteen focused tests cover plan/default determinism, preserved complete
  declarations/extensions, binding metadata, schema diagnostics, missing
  registered schemas, focus checks (including later views), provider/model
  cycles, endpoint directions, runtime-equivalent binding cycles, widget
  cross-field invariants, malformed-node/diagnostic bounds, one profile and
  catalog snapshot across all stages, and non-execution. Final gate:
  warning-free build, 844/844 C++ + 5/5 Python green, and `git diff --check`
  clean.
- Next: implement Python behavioral parity over the same generated artifacts
  and a shared accept/reject + stable-diagnostic corpus, then wire `avui
  validate`/`check` and canonical `config normalize` directly to the complete
  pipeline. Do not create a second parser or validator path.

### M4e-1 — Python safe source + structural parity (COMPLETE, 845 C++ / 29 Python tests green; M4 ACTIVE)

- `python/avui/config/source.py` is the first real AVUI/Python loader layer,
  matching C++ Table 8.8 stages 1–2 rather than wrapping a permissive native
  object loader (AVUI-CFG-003–006/027/028). It composes PyYAML syntax nodes
  through a closed YAML 1.2 core resolver, then performs AVUI-owned conversion
  into JSON-compatible data with byte/node/depth bounds, per-node RFC 6901
  provenance, duplicate/non-scalar key rejection, recursive-alias rejection,
  exact one-document handling, and a custom-tag set containing only sequence
  `!append`. JSON uses the same front end; YAML 1.1 `yes`/`on` stay strings;
  explicit bad core tags and non-finite/out-of-range numbers are errors.
- Python now exposes the same immutable diagnostic shape as C++: stable code,
  severity, message, file/line/column, object path, optional suggestion, and
  import chain, plus content-vs-environment failure separation for CLI exit
  codes. Exact `schema: avui.app/v1` checking never infers a version.
- `python/avui/config/structure.py` validates stage 5 against the exact
  packaged/generated Draft 2020-12 artifact. It maps JSON-Schema failures to
  the C++ stable code families for type/required/enum/pattern/range/unknown/
  unique/schema/limit, emits one unknown-key diagnostic with edit-distance
  suggestion per key, preserves `x-` extensions, applies only
  `settings.unknown_keys: warn`, and supports strict mode and bounded
  accumulation. `validate_schema_fragment()` is shared for the later Python
  registered-widget construction stage.
- `tests/config/conformance/stages_1_5.json` is the first shared behavioral
  corpus required by AVUI-CFG-006. Both a C++ GoogleTest and parametrized
  Python tests load its ten YAML/JSON/syntax/schema/unknown/pattern/enum/
  extension/duplicate cases and assert identical accept/reject diagnostic
  code multisets. Extend this artifact as Python stages 3–10 land; do not
  replace it with language-local fixtures.
- Ten focused source tests and four structural tests cover parity details,
  provenance, hostile tags/aliases, explicit tags, bounds, UTF-8/I-O policy,
  diagnostics/suggestions/severity, and accumulation. PyYAML and its type
  stubs are explicit dependencies; `config_schema.py` now satisfies strict
  mypy instead of returning unchecked `Any`. Final gate: warning-free build,
  845/845 C++ + 29/29 Python green, `ruff` clean, strict `mypy` clean for the
  loader and tests, and `git diff --check` clean.
- Next: port bounded local include composition/alias rewriting/typed merge and
  interpolation (stages 3–4), then registry/reference/semantic/security/
  construction stages 6–10. Stages 3–4 subsequently landed in M4e-2. Only
  after the complete Python pipeline is green should `avui validate`/`check`
  and canonical normalization be exposed.

### M4e-2 — Python composition + interpolation parity (COMPLETE, 846 C++ / 45 Python tests green; M4 ACTIVE)

- `python/avui/config/composition.py` implements the Python Table 8.8 stages
  3–4 path over the same `SourceDocument` model as stages 1–2
  (AVUI-CFG-006/016–020/027). Local relative and `file:` imports form a
  bounded, root-confined graph with independent depth/node/byte ceilings,
  import-cycle diagnostics, source provenance/import chains, typed recursive
  mapping merge, sequence replacement, and explicit `!append` concatenation.
  Network and package sources stay closed in the core offline loader.
- Aliased imports namespace provider/model/transform/command/view/widget/
  binding/theme identifiers and rewrite only matching typed references.
  Imported `schema`, `application`, and `imports` declarations never leak
  into their parent. Merge-shape diagnostics name both sources, and malformed
  non-mapping aliased documents are diagnosed without crashing later stages.
- Typed, non-recursive interpolation supports `${env:}`, `${arg:}`, `${file:}`,
  `${cfg:}`, and opaque `${secret:provider/path}` references. Whole-scalar
  substitutions preserve JSON types; embedded structured values serialize
  compactly; cfg references resolve as a bounded dependency graph with cycle
  detection; file reads are origin-relative, root-confined, UTF-8-only, and
  byte-bounded. Secret values are never read, and secret provenance propagates
  through cfg copies.
- `load_structurally_validated_app()` is now the Python stages 1–5 file entry
  point and preserves imported source locations/chains on stage-5 diagnostics.
  `tests/config/conformance/stages_3_4.json` extends AVUI-CFG-006 with shared
  C++/Python cases for aliasing, `!append`, typed env/arg/cfg interpolation,
  secret marking, import/cfg cycles, offline import rejection, and accumulated
  interpolation faults. Ten focused Python composition tests mirror the C++
  acceptance suite, including limits, traversal, UTF-8, and non-execution.
- Final gate: warning-free build, 846/846 C++ + 45/45 Python green, shared
  stages-1–5 and stages-3–4 corpora green in both languages, `ruff` clean,
  strict `mypy` clean for the affected package/tests, and `git diff --check`
  clean.
- Next: port the immutable typed registry catalog, profile selection, closed
  reference symbol table, suggestions, widget tree/slot checks, and bounded
  stages-6–7 loader. These subsequently landed in M4e-3. Derive all built-in
  names/metadata from the generated artifacts or the Python typed registries;
  do not introduce a handwritten validator-only catalog.

### M4e-3 — Python registry + reference parity (COMPLETE, 847 C++ / 68 Python tests green; M4 ACTIVE)

- `python/avui/config/validation.py` implements inert Table 8.8 stages 6–7
  (AVUI-CFG-004/006–009/027). `DeclarativeCatalog` is a frozen metadata
  snapshot sourced from the Python typed core registries plus the exact
  generated application/profile artifacts. Registry validation covers active
  profile selection/override, registered provider/model/parser/widget names,
  the non-serializable callable rule, profile allowlists, injected plugin
  metadata, named transforms, and bounded diagnostic accumulation without
  constructing any registered facility.
- `python/avui/registry.py` is the shared typed metadata source for all 12
  widgets, 12 providers, 14 transforms, and 41 semantic commands; it is not a
  validator-only duplicate. Model and parser names come directly from
  `avui.app/v1`. Child-container, focusable, slot, declarative/code-only, and
  registered schema metadata travel with the typed registrations so later
  construction/runtime work consumes the same snapshot.
- `python/avui/widget_schemas.py` ports the 12 actual self-contained built-in
  Draft 2020-12 config schemas, including effective defaults and
  `x-avui-binding` read/write metadata. The catalog publishes all exact
  `avui.widget/<type>.config/v1` IDs; fragment validation reuses the existing
  stage-5 diagnostic engine for enum/range/unknown failures.
- `python/avui/config/transform_syntax.py` recognizes the exact bounded
  restricted value-transform grammar rather than calling Python `eval` or
  accepting Python syntax. It implements the 512-character/64-node bounds,
  closed literal/path/comparison/boolean/function-call surface, dunder and
  ambient-name rejection, and matches the existing 40+ case C++ transform
  accept/reject corpus (AVUI-DAT-035/036).
- Reference validation constructs one closed provider/model/transform/
  command/widget/theme symbol table, uses longest declared-symbol resolution
  for property/path suffixes, reports suggestions for dangling references,
  rejects duplicate widget/theme identities, and validates exact ordered-
  children and slot composition. Literal payloads and `x-` extension trees
  are never scanned as references. `load_resolved_app()` is the accumulated,
  non-executing stages-1–7 file entry point and retains provenance/import
  chains from included files.
- `tests/config/conformance/stages_6_7.json` adds nine shared C++/Python cases
  for valid references, type/profile errors, dangling names, duplicate/tree
  composition, hostile transforms, profile override, injected plugin/slot
  metadata, and diagnostic bounds. Fourteen focused Python tests additionally
  cover catalog/schema completeness, exact safe-grammar corpus parity, inert
  snapshots, and full stages-1–7 ordering.
- Final gate: warning-free build, 847/847 C++ + 68/68 Python green; all three
  shared config corpora green in both languages; `ruff`, strict affected-file
  `mypy`, JSON validation, and `git diff --check` clean.
- Next: port the generated lint-catalog stage 8, including suppression,
  strict/error-leaning severity, provider usage/staleness, overlapping
  hotkeys, command chains/forms, binding cross-field rules, stable table keys,
  inline-secret detection, view/tree invariants, and the inert stages-1–8
  loader. Preserve the C++ diagnostic order and malformed-node safety. This
  subsequently landed in M4e-4.

### M4e-4 — Python semantic/lint parity (COMPLETE, 848 C++ / 91 Python tests green; M4 ACTIVE)

- `validate_app_semantics()` implements inert Table 8.8 stage 8 from the
  exact packaged/generated `avui.lints/v1` catalog (AVUI-CFG-006/027/031).
  Only catalog IDs are suppressible through `settings.lint.disable`; unknown
  suppressions are stable errors. Catalog `info`/`warning` severities are
  preserved, and only `error-leaning` entries promote under strict mode.
  Messages/remediations are materialized from the artifact rather than a
  validator-local lint string table.
- Provider semantics distinguish unused declarations from bound providers
  lacking any provider/binding stale policy. Command and command-stream
  declarations enforce exactly one shell/non-shell execution form, non-empty
  argv, bounded parallel overlap, minimum combined-provider inputs, and safe
  non-shell `cmd` tokenization. The tokenizer recognizes quoting/escaping but
  rejects every unquoted shell metacharacter and never invokes a shell
  (AVUI-DAT-012).
- Binding checks cover duplicate IDs, fallback-policy values,
  sample-every-N/window parameters, and keyed-model upsert targets. Keymap
  duplicates are reported only when scopes may overlap; command aliases must
  transitively reach a typed registered handler and cycles lint each stranded
  declaration. Table widgets warn on models without stable keys.
- View roots must choose `children` or `slots`; focusability is derived from
  the typed widget registry; scroll views accept at most one child. Inline
  secret linting uses the generated catalog, skips opaque `x-` trees and
  `${secret:}` references, and honors secret-path propagation from stage 4.
  Malformed preceding-stage nodes are skipped safely and diagnostics remain
  bounded. `load_semantically_validated_app()` is the accumulated inert
  stages-1–8 entry point.
- `tests/config/conformance/stage_8.json` adds ten shared C++/Python semantic
  cases covering suppression/strictness, provider use/staleness, execution
  forms, binding rules, command cycles, view/scroll invariants, inline-secret
  opacity, unknown lint IDs, and table keys. Thirteen focused Python tests
  additionally cover severity, exact paths, limits, malformed-node safety,
  and end-to-end stage ordering.
- Final gate: warning-free build, 848/848 C++ + 91/91 Python green; all four
  shared config corpora green in both languages; `ruff`, strict affected-file
  `mypy`, JSON validation, and `git diff --check` clean.
- Next: port stage 9 security classification and validation: explicit
  executable-artifact marking, required/requested capabilities, profile and
  trust stance decisions, attributable grants, shell gates, source ownership/
  mode checks, origin-relative declared-path confinement, plugin permissions,
  one profile override across stages, and the inert stages-1–9 loader. This
  subsequently landed in M4e-5.

### M4e-5 — Python security/capability parity (COMPLETE, 849 C++ / 120 Python tests green; M4 ACTIVE)

- `python/avui/config/security.py` ports the inert Table 8.8 stage 9 surface
  (AVUI-CFG-006/025–028). Public frozen value types expose the exact stable
  `inspect-only`/`restricted`/`trusted` stances, deterministic executable-
  artifact classification, required/requested capability sets, injected
  grants, profile override, `no_shell`, permission checking, allowed roots,
  and diagnostic bounds. `load_security_validated_app()` is the accumulated
  stages-1–9 file entry point and shares one effective profile override with
  stage 6.
- Capability use is derived only from declarative metadata: command process,
  shell, HTTP/socket, plugin, marked-secret, and enabled MCP/AHP declarations.
  `settings.capabilities` remain requests and never self-grant. The generated
  profile matrix is authoritative; known-profile unknowns and denials are
  diagnosed before trust posture, trusted allowlisted uses require exact
  externally injected grants, restricted posture rejects powerful features,
  and inspect-only permits inert process/network/plugin inspection while
  rejecting shell and enabled controls. No declaration is executed or loaded.
- POSIX source ownership and group/world-write inspection mirrors C++ and is
  a safe no-op when the platform lacks those APIs. Unsafe source files warn
  and cannot authorize shell. Provider `path`/`cwd`, theme, persistence, and
  plugin paths resolve relative to their declaring source, skip opaque secret
  paths, and are confined to injected roots; the file entry point defaults to
  the root config directory. Existing writable plugin paths are hard errors.
- `tests/config/conformance/stage_9.json` adds 12 shared C++/Python cases for
  classification, inspect/restricted/trusted posture, grants, document and
  plugin requests, controls, shell/profile gates, override, malformed nodes,
  and diagnostic ceilings. The C++ conformance runner consumes the same file.
  Seventeen focused Python tests additionally pin paths and POSIX permission
  behavior plus end-to-end stages 1–9.
- Final gate: warning-free existing C++ build, 849/849 C++ + 120/120 Python
  green; all five shared config corpora green in both languages; `ruff`,
  strict `mypy`, JSON validation, and `git diff --check` clean.
- Next: port stage 10 construction planning and post-build invariants from
  `cpp/src/config/construction.cpp`: deterministic complete inert plan,
  registered widget default materialization, dependency ordering, widget
  schema/binding metadata checks, focus eligibility/scope, provider/model and
  binding cycles, widget cross-field invariants, one catalog/profile snapshot,
  bounded diagnostics, and `load_fully_validated_app()`. Add one shared stage-
  10 corpus before exposing CLI validation/normalization; keep the stage inert
  and prove command/plugin declarations are not executed. This subsequently
  landed in M4e-6.

### M4e-6 — Python construction-plan parity (COMPLETE, 850 C++ / 145 Python tests green; M4 ACTIVE)

- `python/avui/config/construction.py` completes Python Table 8.8 stage 10
  (AVUI-CFG-006/025/027–029). `ConstructionPlanOptions`, `ConstructionPlan`,
  `ConstructionResult`, `build_app_construction_plan()`, and
  `load_fully_validated_app()` are exported from `avui.config`. The plan is a
  deterministic JSON-compatible value and remains completely off-terminal:
  no provider/widget/model/plugin factory, process, secret, or backend is
  invoked.
- Plans contain the effective application/profile and profile defaults merged
  with declared settings, preserved complete provider/model/transform/binding/
  command/keymap/theme/persistence/control/plugin declarations and top-level
  extensions, dependency-first provider/model order, declaration-order
  bindings/themes, lexical command order, per-view roots/focus entry, and a
  flat preorder widget plan with parent relation, source/provenance, focus
  eligibility, and recursively materialized registered defaults.
- Post-build checks share the one typed `DeclarativeCatalog` snapshot used by
  stages 6 and 8. They reject registered widget types lacking schemas,
  type-specific fragment defects, invalid focus scope/eligibility, provider
  and model-host cycles, unsupported widget binding properties/directions,
  provider write-back, multi-binding cycles, progress range/clamp violations,
  and overlong per-child container vectors. A single two-way binding's inverse
  edges remain legal. Malformed earlier-stage nodes are skipped safely and
  construction diagnostics have their own stable ceiling.
- The full loader resolves one profile override with precedence construction
  then security then registry, injects it into all affected stages, and forces
  semantic/construction metadata to the registry catalog snapshot. It still
  builds a plan when parseable earlier stages report diagnostics, preserving
  the established accumulate-all stage order.
- `tests/config/conformance/stage_10.json` adds 12 shared C++/Python cases for
  exact plan fields/defaults/orders, widget fragment/schema checks, focus,
  graph and binding cycles, binding access, cross-field invariants, profile
  override, malformed safety, and diagnostic bounds. Thirteen focused Python
  tests mirror the C++ construction acceptance suite and include a real
  `/usr/bin/touch` command declaration whose marker remains absent.
- Final gate: warning-free existing C++ build, 850/850 C++ + 145/145 Python
  green; all six shared config corpora green in both languages; `ruff`, strict
  `mypy`, JSON validation, and `git diff --check` clean.
- Next: expose the completed pipeline through one Python `avui` CLI entry
  point. Implement `validate`/`check` and canonical `config normalize` first,
  with stable diagnostics/exit codes and no alternate parser path; then add
  the spec-pinned inspect/explain-layout/doctor surfaces before runtime
  run/record/replay and real terminal backends.

### M4f-1 — Validation and normalization CLI (COMPLETE, 850 C++ / 156 Python tests green; M4 ACTIVE)

- `python/avui/cli.py`, `python/avui/__main__.py`, and the `avui` project script
  expose the first standalone declarative CLI surface (AVUI-CLI-002/003/007–
  009). `validate` and its exact `check` alias always call the single stages-
  1–10 loader; no command, provider, plugin, terminal, or control-plane
  facility is constructed. They support repeatable JSON-typed `--set`,
  `--no-shell`, profile override, the three trust stances, strict lint
  promotion, and deterministic text or `avui.validation/v1` JSON reports that
  include executable-artifact and required/requested-capability
  classification. Exit status is stable: 0 success, 1 content errors, and 2
  usage/environment faults. Unknown flags are argparse usage failures.
- Tooling defaults to inspect-only. Explicit `--trust trusted` is an
  attributable CLI grant for capabilities the generated profile matrix marks
  allowlisted; active-profile denials still win, and document
  `settings.capabilities` remain requests that never self-grant. The tooling
  remains off-terminal under every trust value. The validation report schema
  name is provisional pending missing spec file 15's final conformance/output
  schema ownership, but it is already explicitly versioned as required by
  AVUI-CLI-007.
- `python/avui/config/normalize.py` and `avui config normalize` implement
  AVUI-CFG-029/AVUI-CLI-004. Successful input is fully validated first, then
  includes are removed after expansion, non-secret interpolation and effective
  application/profile settings are materialized, all registered widget
  defaults become explicit, keys are sorted deterministically, `x-` trees and
  `${secret:}` references remain intact, and JSON is the default (canonical
  YAML is available with `--format text`). Output goes to stdout or through a
  same-directory fsync + atomic replace for `--out`; the command refuses input
  overwrite and never writes output after validation failure. Equal models are
  byte-identical and normalized output is idempotent.
- Making registered button defaults explicit exposed a cross-runtime layering
  defect: its optional `command` default is the empty string, but stage 7 had
  treated any present string as a namespaced reference. Both C++ and Python now
  treat an empty optional reference as absent; required/non-empty constraints
  remain stage-5 schema responsibilities. The shared stages-6–7 corpus carries
  the regression, bringing that corpus to ten cases.
- Ten CLI acceptance tests cover the alias/report shape, accumulated defects,
  exit mapping, typed arguments/strictness, trust and shell gates, hostile
  command non-execution, include/default/extension/secret normalization,
  deterministic JSON/YAML equivalence, atomic writes, idempotence, input
  preservation, the module entry point, and unknown flags. Final gate:
  warning-free build, 850/850 C++ + 156/156 Python green; all six shared config
  corpora pass in both languages; `ruff`, strict `mypy`, JSON validation, and
  `git diff --check` are clean.
- Next: add the generated-artifact `schema` and complete `version` surfaces,
  then the full-pipeline `inspect` report. Follow with `explain-layout` only
  once it can report the five AVUI-CFG-030 derivation fields from real layout
  data; do not fabricate them from construction plans. `doctor`, run/record/
  replay, migration/reload, and real backends remain after those tooling
  surfaces.

### M4f-2 — Schema and version CLI (COMPLETE, 850 C++ / 161 Python tests green; M4 ACTIVE)

- `avui schema [--kind app|profiles|lints]` publishes the generated artifacts
  required by AVUI-CLI-012. JSON is the default and is emitted byte-for-byte
  from the packaged resource—not parsed and reserialized—so the CLI cannot
  silently diverge from the validator's exact application schema, profile
  matrix, or lint catalog. `app` is the default kind; `--format text` provides
  a compact human identifier/count summary while JSON retains each artifact's
  own versioned shape.
- `python/avui/config_schema.py` now owns the closed kind-to-resource mapping
  and cached `published_schema_text()` accessor; the existing parsed accessors
  load through the same text source. Existing generator-drift tests continue
  to prove the packaged resources equal the repository publications.
- `avui version` reports package/tool `0.0.0`, `avui.app/v1`,
  `avui.profiles/v1`, and `avui.lints/v1` in text or versioned
  `avui.version/v1` JSON. The stable C ABI is not implemented and its owning
  spec file 11 does not exist, so the report explicitly uses
  `{status: not-published, version: null}` instead of inventing an ABI number.
  This is a real capability/status report; AVUI-CLI-012's ABI-version portion
  remains open until the ABI exists.
- Five new parametrized acceptance cases verify all three exact artifact byte
  streams, default/human schema behavior, and both version formats. Final gate:
  850/850 C++ + 161/161 Python green; affected Python formatting, `ruff`,
  strict `mypy`, and `git diff --check` are clean.
- Next: implement the full-pipeline `inspect` report with resolved sections,
  closed references, provenance/import chains, provider/binding graph,
  effective profile, trust, capability classification, and parsed control
  enablement. Keep secret references opaque and execute/load nothing.

### M4f-3 — Resolved inspection CLI (COMPLETE, 850 C++ / 164 Python tests green; M4 ACTIVE)

- `python/avui/config/inspection.py` exports `INSPECTION_SCHEMA` and
  `build_app_inspection()`. Its deterministic `avui.inspect/v1` model contains
  the resolved include-expanded/interpolated document, top-level section
  summaries, effective profile, explicit inspect-only stance, executable-
  artifact/required/requested-capability classification, parsed control block,
  the inert construction plan, and accumulated diagnostics. The report shape
  is explicitly versioned but remains provisional pending missing spec file
  15's final observability/conformance schema ownership (AVUI-CLI-007).
- Reference inspection walks only schema-owned reference fields—it never scans
  literal payloads or extension values as references. It reports object path,
  spelling, closed namespace, longest resolved symbol, property suffix,
  document-vs-typed-registry origin, exact source location, and import chain.
  Named binding transforms are included when they resolve; restricted
  expressions remain expressions rather than being mislabeled as symbols.
- Graph output contains typed/source-located provider and model nodes,
  dependency-first provider-source/model-host edges, and binding edges with
  ID, direction, endpoints, transform chain, and provenance. A full sorted
  provenance table records every expanded node, declaring file, import chain,
  and whether the node is an opaque secret reference. Imported aliased names
  retain their included-file locations and importing root chain.
- Both resolved documents and copied construction plans use conservative
  key-based redaction for inline password/token/secret/credential/API-key/
  authorization values, including inside `x-` trees. `${secret:...}` strings
  remain opaque references and are intentionally preserved. Diagnostics never
  print declaration contents. This is the safe behavior available before
  missing spec file 14 publishes the full redaction matrix.
- `avui inspect <config>` always runs the one stages-1–10 loader with the
  non-executing inspect-only stance. It supports the spec-owned `--set`,
  `--no-shell`, and text/JSON formats; it does not expose profile/trust
  elevation, and no declared command/provider/plugin/control transport is
  invoked. Content-invalid documents return exit 1 with a partial resolved
  report; I/O faults return exit 2 with the same stable envelope. Text output
  gives a compact section/reference/graph/provenance summary plus diagnostics.
  `--plugin-path` remains unexposed until missing spec file 14 defines plugin
  manifest discovery; accepting a no-op search flag would be misleading.
- Three acceptance tests cover include alias provenance, document and registry
  references, all graph families, parsed control state, executable
  classification, hostile command non-execution, text/JSON equivalence of the
  important fields, inline redaction with secret-reference preservation, and
  partial content/environment reports. Final gate: 850/850 C++ + 164/164
  Python green; affected Python formatting, `ruff`, strict `mypy`, and
  `git diff --check` are clean.
- Next: the remaining CLI surfaces depend on capabilities not yet present.
  `explain-layout` requires real per-widget measure/arrange derivations,
  `doctor` needs real backend/plugin/secret discovery, run/record/replay need a
  Python runtime/backend, and reload/migration need missing files 13/versioned
  migrations. Advance M4 with the real terminal backend/runtime seam rather
  than shipping fabricated reports or no-op commands.

### M4g-1 — Typed capability-discovery contract (COMPLETE, 854 C++ / 164 Python tests green; M4 ACTIVE)

- `backend/capabilities.hpp` now carries data-only `TerminfoHints` and
  `ActiveProbeResults` inputs. Terminal/platform code performs all I/O and
  passes typed observations into `discover_profile()`; `avui_core` still owns
  no terminal headers, handles, escape sequences, or probing side effects
  (AVUI-BCK-005/006/007).
- Discovery validates a positive probe deadline, deterministically merges
  terminfo/platform observations, environment hints, bundled profile
  constraints, cached or live bounded-probe evidence, and the explicit color
  override. The resulting immutable capability profile records its normative
  source order, completed probe names, timeout, and whether evidence came from
  cache.
- `TERM=dumb` is a final non-interactive constraint: color, cursor/title,
  mouse/focus/paste/Kitty, and synchronized-output capabilities remain off
  even when stronger environment, terminfo, or stale cached-probe claims are
  present (AVUI-BCK-010).
- Four focused tests cover typed terminfo authority, cached active-probe
  refinement/provenance, hostile elevation of `TERM=dumb`, and invalid probe
  deadlines. Final gate: 854/854 C++ + 164/164 Python green; warning-enabled
  compilation, terminal-dependency boundary scan, and `git diff --check` are
  clean.
- Next: implement the production POSIX ANSI/VT adapter as a separate CMake
  target. It must own terminal setup/restoration, terminfo and bounded probes,
  raw input, signal-safe resize notification/debounce, and transactional VT
  output while keeping `avui_core` terminal-independent.

### M4g-2 — POSIX terminal-session substrate (COMPLETE, 860 C++ / 164 Python tests green; M4 ACTIVE)

- CMake now builds terminal-dependent code in the separate
  `avui_backend_ansi_vt` / `avui::ansi_vt` target. Its public
  `TerminalTransport` boundary contains no descriptors, termios records,
  signal constants, terminfo handles, or platform headers; `avui_core`
  remains mechanically terminal-independent (AVUI-BCK-001/005).
- The production POSIX transport is inert until explicit `acquire()`. It
  validates that both streams are terminals, records terminal mode and input
  flags, enters bounded nonblocking raw input, and rolls every completed step
  back on partial startup failure. `release()` and destruction restore the
  exact saved termios/flags and process signal disposition idempotently
  without throwing (AVUI-BCK-002/013).
- POSIX resize delivery uses nonblocking close-on-exec self-pipes. The
  `SIGWINCH` handler only preserves `errno` and writes one byte to each active
  session; normal code drains/coalesces notifications. A bounded process
  registry preserves/restores the host's previous handler, supports distinct
  physical terminals, and rejects acquiring the same physical terminal twice
  (AVUI-RUN-005, AVUI-BCK-011).
- Reads distinguish data, would-block, EOF, and typed fatal terminal loss;
  writes retry interrupts, complete one logical flush, report would-block as
  recoverable, and type terminal loss as fatal. Size reads reject impossible
  zero dimensions. Optional ncurses/terminfo linkage is private to this target
  and translates `setupterm`/`tiget*` data into backend-neutral
  `TerminfoHints`; builds without terminfo remain supported (AVUI-BCK-007/013).
- Six real pseudo-terminal tests cover raw-mode entry/exact restoration,
  bounded input/output, signal-safe resize coalescing and host-handler
  restoration, duplicate physical acquisition, typed terminfo observations,
  and pre-mutation non-terminal rejection. Final gate: 860/860 C++ + 164/164
  Python green; warning-enabled build and `git diff --check` are clean.
- M4g-3 subsequently added `AnsiVtBackend` over this transport, and M4g-4
  completed its bounded active probes/cache plus real PTY conformance.

### M4g-3 — Direct ANSI/VT Backend contract (COMPLETE, 875 C++ / 164 Python tests green; M4 ACTIVE)

- `AnsiVtBackend` is a production `Backend` implementation over the transport
  seam. Explicit initialization acquires the terminal, merges process or
  injected environment, private terminfo observations, typed probe/cache
  evidence, size, and explicit color override into `avui.caps/v1`; it refuses
  interactive mode when cursor addressing is unavailable, including the hard
  `TERM=dumb` posture, and rolls partial setup back before propagating a typed
  error (AVUI-BCK-004/006/010/013).
- Output transactions are bounded and single-flush. Every run uses an absolute
  cursor position, validates wide-cell pairs before emitting, clips only at
  complete-cell boundaries, capability-degrades style/color, gates individual
  attributes, emits direct `38;2`/`48;2` truecolor, and safely brackets
  capability-gated OSC 8 links. Clear regions use clipped absolute row writes;
  cursor visibility/shape, sanitized bounded title, and optional DECSET 2026
  synchronized output are committed in the same transaction
  (AVUI-BCK-004/012, AVUI-REN-002/011).
- Terminal-controlled OSC payloads are independently defended: malformed,
  control-bearing, over-bound, or unadvertised hyperlinks are dropped and
  counted; titles pass through the terminal-text sanitizer, newline folding,
  and UTF-8-safe byte bounds. Transaction overflow and would-block preserve
  the previous committed frame via `commit()==false`; a configured run of
  repeated recoverable failures escalates to typed fatal terminal loss without
  including control bytes in diagnostics (AVUI-TXT-006, AVUI-BCK-013).
- Input-mode negotiation emits reversible bracketed-paste, focus, X10/SGR
  mouse, and Kitty progressive-keyboard push/pop sequences only when the
  immutable profile advertises them. `InputNormalizer` now decodes Kitty text,
  associated composed text, portable modifiers, named navigation/edit/F1-F24
  keys, repeat events, and safely drops releases/malformed scalars while
  preserving legacy decoding (AVUI-BCK-012, AVUI-EVT-004/005).
- Raw input is read in bounded chunks and normalized into a bounded event
  queue. The common `Backend` contract now exposes end-of-input/disconnect as
  a consumable lifecycle intent rather than fabricating an event; headless has
  the same scriptable seam. Resize self-pipe notifications are coalesced,
  settled against the injected monotonic clock at 120 ms, then re-read once,
  update only profile dimensions, and enqueue a priority `view.resized` direct
  event. The existing frame pipeline observes the changed size, bumps geometry
  epoch, and promotes full damage (AVUI-BCK-006/011).
- Shutdown is idempotent and attempts the fixed restoration order: leave the
  alternate screen and disable negotiated modes/enhancements, restore
  canonical input/echo, show the cursor, then release terminal hooks; any
  orderly failure triggers a best-effort complete VT reset and cleanup errors
  are counted (AVUI-BCK-002).
- Eleven deterministic transport-fake tests pin the exact byte stream,
  discovery/refusal, restoration order, clipping/color degradation, OSC
  defense, input modes, normalized input/EOF, resize settle, transaction
  bounds/failure escalation, wide-run validation, and queue bounds. Three core
  tests pin Kitty decoding and one pins the common headless EOF intent; the six
  real PTY transport tests remain green. Final gate: 875/875 C++ + 164/164
  Python green; warning-enabled build, core terminal-dependency scan, and
  `git diff --check` are clean.
- M4g-4 subsequently completed the optional bounded probe/cache layer and real
  PTY end-to-end transaction/resize/restoration test. Next: wire the runtime
  and CLI runner onto this backend.

### M4g-4 — Bounded probes/cache + real PTY conformance (COMPLETE, 883 C++ / 164 Python tests green; M4 ACTIVE)

- Opt-in active discovery sends DA1, XTVERSION, two `CSI 6n` width checks, and
  the Kitty keyboard query together under one hard monotonic deadline (default
  100 ms, stricter than four sequential deadlines). Width glyphs are isolated
  in the alternate screen; UTF-8-disabled profiles skip that probe. The parser
  accepts only structurally valid replies, publishes completed probes in fixed
  normative order, derives cursor/terminal identity, emoji/ambiguous width,
  Kitty protocol, and conservative known-terminal sync-output/hyperlink
  evidence, and preserves every unrecognized byte as real user input
  (AVUI-BCK-007/012).
- Probe I/O is bounded to 64 KiB and uses the transport's interrupt-safe,
  monotonic bounded readability wait. Would-block or timeout yields an honest
  active-probe source with no invented evidence; EOF during acquisition is
  typed fatal and executes complete restoration. `TERM=dumb` is rejected
  before cache or live-probe terminal traffic. Delayed validated CSI replies
  remain harmless under the normalizer, and a specific bounded DCS XTVERSION
  filter prevents late version text from leaking as fake Alt/text input while
  preserving a real Alt+P after ESCDELAY.
- The optional persistent cache is keyed by TERM, bounded to 64 entries/64
  KiB, and stores only typed known fields. Default location follows
  `$XDG_CACHE_HOME/avui` or `$HOME/.cache/avui`; callers may inject/disable it.
  Reads reject symlinks, non-regular files, wrong ownership, writable group/
  other modes, malformed JSON, unknown/reordered probes, invalid enums, and
  oversized data. Writes use owner-only directories/files, bounded merge,
  `O_EXCL` temporary creation, full write + `fsync`, and atomic rename. Every
  cache fault is an optional-acceleration miss, never a startup failure.
- Five deterministic tests cover complete live refinement with preserved user
  input, zero-round-trip cache reuse, timeout degradation, probe-time EOF
  restoration, multi-TERM cache retention, and insecure-file rejection. A
  core normalizer test covers late XTVERSION vs real Alt+P, and invalid
  normalizer escape bounds now fail at construction rather than risking a
  zero-progress decoder.
- A real pseudo-terminal test instantiates the production transport and full
  `AnsiVtBackend`, feeds its output through a small VT state machine, verifies
  alternate-screen/cursor state plus absolute rendered cells, round-trips raw
  keyboard input into `input.text`, drives actual `TIOCSWINSZ` + signal-safe
  self-pipe + virtual 120 ms settle into `view.resized`, and confirms both VT
  state and exact saved termios restoration at shutdown (AVUI-BCK-002/004/011,
  AVUI-REN-011).
- Final gate: 883/883 C++ + 164/164 Python green; warning-enabled build, core
  terminal-dependency scan, and `git diff --check` are clean. The production
  POSIX direct ANSI/VT backend is complete against files 00–09. M4g-5
  subsequently built the single-writer runtime session around it. Next:
  declarative runner wiring and required C++ Windows VT/ConPTY/legacy tiering
  on a Windows-qualified path (AVUI-BCK-009).

### M4g-5 — Single-writer runtime session (COMPLETE, 898 C++ / 164 Python tests green; M4 ACTIVE)

- Added the backend-neutral `RuntimeSession` executable seam over
  `Application`, `Backend`, `Queue`/`Scheduler`, and `FramePipeline`. Session
  construction is terminal-inert and claims exactly one runtime owner per
  Application; removable lifecycle-hook tokens prevent dangling callbacks
  when an unstarted session is discarded. Startup performs Backend acquisition
  and input-mode negotiation at the named acquisition step, requires a real
  successful first-frame commit before the `RUNNING` transition is observed,
  and executes ordered shutdown/restoration before propagating any partial-
  startup failure (AVUI-RUN-003/004/025/029, AVUI-BCK-001/002).
- The explicit run loop stamps normalized backend input into the Application's
  monotonic sequence/time domain, admits at most one input-lane batch per
  cycle, retains rejected input for backpressure, drains timers and all lanes
  through the existing fairness policy, and attempts at most one due frame.
  Wait bounds are computed from the next monotonic timer, the pipeline FPS
  deadline, and a 10 ms decoder/host-wakeup ceiling; the Backend owns the
  bounded platform wait. Both `run()` and deterministic non-blocking
  `run_cycle()` are public embedding surfaces (AVUI-RUN-007/033/037/039).
- Host and EOF/disconnect stops enter the thread-safe lane-0 emergency path.
  Resize events use latest-value callback replacement under their coalescing
  key. If shutdown admission engages while lane 0 drains, lower-lane callbacks
  are no longer executed afterward; scope cancellation discards their queued
  remnants, preventing stale mounted-state mutation after teardown.
- The starting thread is recorded as the sole UI writer and every cycle
  asserts that identity. Handler, timer, pipeline, backend-poll, backend-wait,
  and fatal-output exceptions transition through failure and ordered cleanup
  before escaping. Destroying a started session is a final RAII restoration
  guard; backend shutdown remains idempotent.
- `Backend::wait_for_event` now expresses the common bounded wait contract.
  The POSIX transport polls both terminal input and the SIGWINCH self-pipe for
  runtime activity, while active probes retain a narrower input-only wait so
  resize traffic cannot spin the probe deadline. `FramePipeline` exposes only
  backend-neutral pending-work/next-frame-deadline scheduling state.
- Eleven deterministic session tests cover inert/exclusive ownership, hook
  removal, first-frame ordering, full `run()`, input stamping/dispatch,
  latest-resize coalescing, EOF shutdown, startup and handler failure cleanup,
  destructor restoration, writer identity, and bounded multi-cycle input.
  An Application guard test independently proves `STARTING -> RUNNING` cannot
  occur without explicit successful-commit confirmation. Two queue tests pin
  latest-value replacement and the no-post-shutdown lower-lane rule. A
  production PTY test drives `Application` + `RuntimeSession` +
  `FramePipeline` + `AnsiVtBackend` together through startup VT state, absolute
  first-frame paint, raw input, lane-0 quit, and exact termios/VT restoration.
- Final gate: 898/898 C++ + 164/164 Python green; warning-enabled build, core
  terminal-dependency scan, and `git diff --check` are clean. Next: make the
  declarative `run` surface construct this session, and implement the required
  Windows backend tiers on a Windows-qualified build path.

### M4h-1 — Typed declarative property assignment (COMPLETE, 900 C++ / 164 Python tests green; M4 ACTIVE)

- `PropertyCoordinator` now owns a deterministic, lifetime-safe registry of a
  widget's reactive properties. Declarative construction can look properties
  up by name, enumerate them for diagnostics/inspection, and capture the
  current config-eligible values without knowing concrete widget types.
- JSON values cross the type-erased boundary through `assign_config`, then use
  the existing typed property's normalization, validation, equality,
  observer, transaction, and invalidation path. Unknown properties,
  non-configurable properties, JSON type errors, and property-level validation
  failures are rejected without changing the previous value; duplicate live
  property names are rejected at construction.
- Two tests pin typed/validated assignment and inspection plus coordinator
  registration across property lifetime. Final gate: 900/900 C++ + 164/164
  Python green; warning-enabled build, core terminal-dependency scan, and
  `git diff --check` are clean.
- Next: consume this seam while turning a fully validated `ConstructionPlan`
  into owned, configured widget forests. Construction must explicitly apply
  common fields and container/model-specific state or reject it with a typed
  error; it must never silently render widget defaults in place of validated
  configuration.

### M4h-2 — Validated plan to live widget forests (COMPLETE, 905 C++ / 164 Python tests green; M4 ACTIVE)

- Added the backend-neutral `config::instantiate_widget_forest` boundary.
  It invokes only config-aware registered factories and turns the deterministic
  flat stage-10 preorder into per-view owned root forests, preserving child and
  root declaration order, parentage, configuration ID provenance, source
  location, focus entry, and stable lookup by widget ID. It does not mount a
  tree, start providers, or touch a terminal.
- Every live widget is checked against the factory's validated ID and registered
  type spelling. The builder verifies view/root metadata, preorder parent
  availability, exact `root:N`/`child:N` relations, same-view parent/focus
  ownership, and rejects unrepresentable named slots. Legacy zero-argument
  factories are not declaratively accepted because they cannot promise to
  preserve validated configuration.
- Common `tags` and `classes` become normalized Config-provenance tag
  assignments; `x-*` extension data is intentionally inert per AVUI-CFG-015.
  All reactive fields assign through M4h-1. Explicit adapters cover Stack,
  Dock, Overlay, and ScrollView policies; TextArea/TextView highlight rules;
  and Table columns, sort descriptors, and string/per-column filters. Progress
  ranges use dependency-safe assignment ordering so a valid range disjoint
  from the constructor default cannot fail mid-application.
- The live boundary never silently substitutes constructor defaults. A
  non-empty open-shape `constraints`/instance `style`, per-widget `theme`,
  inline renderer body, named slot without an adapter, model/buffer reference,
  or any unknown/unexposed field raises `RuntimeConstructionError` carrying
  the widget ID and exact object path. Model/buffer references are explicitly
  reserved for the next application-graph constructor, which must instantiate
  declarations before selecting injected widget constructors.
- Five tests cover real nested forests and provenance, disjoint progress
  ranges, highlights/table/container adapters, unsupported-field diagnostics,
  config-aware factory enforcement, and malformed plan ordering. Final gate:
  905/905 C++ + 164/164 Python green; warning-enabled build, core terminal-
  dependency scan, and `git diff --check` are clean.
- Next: construct the declared model graph and inject referenced models/buffers
  into data widgets, then assemble/mount the selected view into the existing
  `WidgetTree` + `RuntimeSession` host.

### M4h-3 — Declarative model graph + collection injection (COMPLETE, 910 C++ / 164 Python tests green; M4 ACTIVE)

- Added `config::instantiate_model_graph`, which constructs the eight core
  Table 7.18 model kinds into an Application-attached `ModelRegistry` in the
  stage-10 dependency order. It remains terminal-inert and starts no provider.
  Model-order entries are exact/unique/total over declarations; selection and
  validation hosts must already exist and have the required whole-model type.
- Scalar, object, keyed-list, selection, tree, table, validation, and stream
  declarations now receive type-specific construction and initial-state
  handling. Inapplicable fields are rejected with `ModelConstructionError`
  carrying the model ID and JSON object path. Scalar declarations get typed
  zero/empty defaults when `value` is absent; keyed records reject unusable
  initial keys; tree parents resolve independent of input row order and reject
  missing/cyclic ancestry; selection keys must exist in their host.
- Table/stream buffers enforce a live 1–1,000,000 capacity bound and declared
  eviction policy; non-evicting buffers reject oversized initial state instead
  of dropping it. Table columns are bounded, unique, typed, and use canonical
  layout lengths. `ColumnMeta` now preserves optional declarative display
  headers and initial hidden state, and Table copies both into its live column
  specs without changing existing aggregate call sites or JSON output when
  they are absent.
- `RuntimeWidgetServices` lets the strict M4h-2 forest builder receive this
  model registry. Core ListView/Table model references select their injected-
  model constructors before widget creation; `model`/`items` aliases and
  optional `row_key` must agree with the referenced KeyedList/Table model.
  Overridden factories must provide their own future injection adapter rather
  than being bypassed by built-in construction.
- Five tests cover all model kinds and dependency hosts, typed scalar defaults,
  exact ListView/Table identity injection plus column presentation metadata,
  type-specific rejection, and corrupted model-order rejection. Final gate:
  910/910 C++ + 164/164 Python green; warning-enabled build, core terminal-
  dependency scan, and `git diff --check` are clean.
- Next: instantiate explicit bindings/providers/commands and the scalar/
  stream widget-model shorthands, then assemble and mount a selected view into
  the existing `WidgetTree` + `RuntimeSession` host.

### M4h-4 — Declarative reactive binding graph (COMPLETE, 914 C++ / 164 Python tests green; M4 ACTIVE)

- Added `config::instantiate_binding_graph`, which registers every live widget
  in a forest, exposes all config-eligible reactive properties through a typed
  adapter, and constructs the plan's explicit Schema 7.2 bindings in exact
  deterministic `binding_order`. The order must be unique and total over the
  declaration array; failures carry the binding ID and declaration/order JSON
  path through `BindingConstructionError`.
- `PropertyBase` now supports type-erased observer registration/removal, so the
  generic adapter preserves each `Property<T>`'s existing normalization,
  validation, equality, invalidation, and observer semantics without a
  concrete-widget switch. This makes declarative one-way-to-source and two-way
  bindings use the same safe reactive path as bindings assembled directly in
  C++.
- Runtime graph construction remains terminal-inert. After every binding has
  resolved and subscribed, it explicitly queues one current-value delivery for
  model and widget forward sources; provider sources continue to receive their
  first value through normal provider startup. This keeps the general Binding
  constructor subscription-only while ensuring a declarative view does not
  wait indefinitely for a model mutation before showing initial state.
- Graph member order is deliberate: `BindingEngine` detaches every model/widget
  observer before the widget adapter registry is destroyed. Models and the
  widget forest remain caller-owned and must outlive the graph.
- Four tests cover queued initial projection plus later model changes, generic
  two-way property observation/write-back, safe graph teardown, and corrupted
  binding-order coverage. Final gate: 914/914 C++ + 164/164 Python green;
  warning-enabled build, core terminal-dependency scan, and `git diff --check`
  are clean.
- Next: expose the schema's write-only container/Table fields (and Table's
  string/object filter shape) as live binding adapters, then instantiate
  providers/commands and assemble the selected mounted run host.

### M4h-5 — Complete built-in widget binding adapters (COMPLETE, 915 C++ / 164 Python tests green; M4 ACTIVE)

- The runtime binding registry now covers every core widget property carrying
  `x-avui-binding` metadata, including the write-only non-reactive surfaces:
  Stack axis/gap/cross-fill/tracks, Dock edges/extents, Overlay placements,
  ScrollView axes/requested offsets, and Table columns/sort. Assignments parse
  and validate dynamic JSON before calling the same live widget mutators used
  by direct C++; array writes replace the complete prior value rather than
  leaving stale trailing entries.
- Container widgets expose read-only policy snapshots and whole-vector setters
  required by those adapters. Requested ScrollView offsets are projected
  separately from currently clamped offsets, so a pre-layout bound value is
  not reported as zero merely because the content extent is not known yet.
- Table's schema-level `filter` union is no longer narrowed to its internal
  global-string Property adapter. A dedicated live adapter accepts either a
  global string or a column-to-string object, replaces the other shape,
  validates column/filterability, and observes both global and per-column
  changes for legitimate two-way write-back. Observer removal is explicit and
  participates in normal binding-graph teardown.
- The construction test drives every write-only field through real model
  bindings, verifies Table filter two-way flow, proves shorter/empty arrays
  replace previous state, and confirms an invalid negative gap is counted as a
  binding error while retaining the last good widget value. Final gate:
  915/915 C++ + 164/164 Python green; warning-enabled build is clean.
- Next: construct providers in `provider_order`, then commands/keymaps and the
  remaining model shorthand links before assembling the selected mounted run
  host.

### M4h-6 — Inert declarative provider graph + ordered activation (COMPLETE, 922 C++ / 164 Python tests green; M4 ACTIVE)

- Added `config::instantiate_provider_graph`, which translates every common
  provider schedule/retry/freshness field from declarative seconds to bounded
  monotonic milliseconds, constructs declarations in exact dependency-first
  `provider_order`, and owns them in one Application-attached
  `ProviderManager`. Construction is acquisition-inert: no provider starts,
  channel subscribes, or child process spawns until the caller explicitly
  calls `RuntimeProviderGraph::start()` after models/widgets/bindings exist.
- Activation walks reverse dependency order, so Combined and external binding
  subscribers are attached before one-shot Static/Callable sources emit.
  Teardown walks the same dependent-first order and is idempotent. A live
  integration test proves a declarative Static provider reaches a Label only
  after the full binding graph subscribes.
- Core Static/Timer/File/System/Test and command factories use the registered
  provider contract. Callable declarations resolve only through an injected
  trusted function keyed by declaration ID; Channel receives the application
  ChannelHub/type registry; Combined receives the live manager and now honors
  both push mode and interval-polled pull snapshots for latest-all/latest-any.
  Command and CommandStream receive injected executor/exec/sandbox/warning
  services; both now reject an absent/unregistered sandbox hook, and the stream
  applies its hook before spawn instead of silently ignoring it.
- Provider declarations are exact/unique/total over `provider_order` and every
  explicit field must have a live adapter. Constructor overrides of explicit
  merge/coalesce/mode are detected and rejected. `encoding`/`errors` remain a
  typed rejection until the byte-decoder policy is added; optional HTTP/socket
  remain unavailable because their owning spec files 10/14 do not exist. The
  file-06 draft names `sequence-window` without declaring a bound/window field,
  so runtime construction rejects it rather than inventing an unbounded join.
- Binding endpoint resolution now re-resolves against the longest registered
  provider/model/widget ID. IDs containing dots therefore retain their
  validated identity instead of being truncated at the first dot and mistaken
  for a value path.
- Tests cover inert construction and explicit lifecycle, reverse-order
  Combined delivery, Timer/Test/Channel execution, seconds conversion and
  non-running Command construction, trusted Callable injection, pull Combined,
  exact-order/unrepresentable-field rejection, dotted provider/model/widget
  binding, and CommandStream sandbox validation. Final gate: 922/922 C++ + 164/164
  Python green; warning build, core terminal-dependency scan, and diff check
  are clean.
- Next: construct commands/keymaps and scalar/stream widget-model shorthand
  links, then assemble/mount the selected view into RuntimeSession. Byte decode
  policies should land with the command/provider parsing pass.

### M4h-7 — Declarative command aliases + live keymaps (COMPLETE, 929 C++ / 164 Python tests green; M4 ACTIVE)

- Added `config::instantiate_command_graph`, which consumes exact/unique/total
  `command_order`, registers every document command as a data-only alias, and
  attaches tracked application-layer key bindings to the live `Keymap`.
  Construction invokes no handler and performs no input or terminal work.
  Semantic target commands must already be registered, so the mounted host
  orders this step after widget `on_mount` hooks register their command
  metadata/handlers. The supplied CommandRegistry, Keymap, and optional widget
  forest must outlive the graph; graph teardown removes only its own aliases
  and bindings in reverse order.
- `CommandRegistry` now resolves bounded alias chains natively rather than
  simulating them with nested proxy invocations. Inner fixed arguments form
  defaults, outer aliases override them, and invocation arguments override
  both. One final semantic handler is selected, so synchronous/async result,
  cancellation, correlation, redaction, and `command.*` events retain exactly
  one public alias lifecycle. Document aliases shadow same-spelled registered
  commands per AVUI-CFG-009, carry live title/description/fixed-argument
  metadata, and remain distinct from namespaced semantic handler IDs.
- The file-07 worked `args.widget` convention resolves through the constructed
  forest, becomes `CommandContext::target`, and is removed before typed target
  argument validation. Button command properties accept and normalize either
  `command:<id>` references or resolved declarative alias IDs. Table's sort
  command accepts the worked-example `key` plus `ascending`/`descending`
  spellings alongside its existing `column` and `asc`/`desc` API.
- Keymap `when` supports the documented `state:*` orthogonal projections and
  the shared bounded widget selector compiler. Only proven distinct values of
  one state dimension may share a chord/layer/scope; arbitrary selectors remain
  conservatively conflicting. Bindings receive tracked IDs for exact graph
  teardown, while Ctrl+Q/F10/Ctrl+\\ remain unshadowable emergency bindings.
- Tests cover fixed-argument/widget-target alias dispatch, alias-chain async
  correlation, cycle/schema rejection, metadata, tracked keymap removal,
  exclusive predicates, exact order, missing targets, invalid selectors,
  emergency-chord rejection, Button reference normalization, and the complete
  worked Table sort alias against a mounted widget. Final gate: 929/929 C++ +
  164/164 Python green; warning build, core terminal-dependency scan, and diff
  check are clean.
- Next: construct scalar/stream widget-model shorthand links, then assemble,
  mount, and activate the selected view as the standalone RuntimeSession host.
  Byte decode policies remain paired with the provider/parser follow-up.

### M4h-8 — Scalar/stream widget-model shorthand links (COMPLETE, 933 C++ / 164 Python tests green; M4 ACTIVE)

- `progress-bar.model` now requires a whole `ScalarModel` and becomes a
  generated one-way BindingEngine declaration targeting the normal reactive
  `value` property. `text-view.model` likewise requires a whole `StreamModel`
  and projects its sequenced bounded record window through an internal typed
  TextView adapter. Generated bindings use deterministic
  `widget-model/<widget-id>` identities, queue initial delivery with explicit
  bindings, share their observer/error/lifetime behavior, and reject explicit
  declarations that would become a second writer for the same target.
- Stream records render as raw text when strings and compact JSON otherwise,
  with one terminating line boundary per record. Pure suffix appends update the
  TextBuffer incrementally. Drop-oldest model eviction removes the exact
  complete front-line span through the new `TextBuffer::consume_front_lines`,
  preserving every retained line ID so paused follow anchors and selections do
  not jump. Changed/upserted windows, direct buffer mutation, and independent
  TextBuffer retention fall back to an authoritative bounded rebuild rather
  than applying stale record-boundary accounting.
- Widget-forest construction validates core-factory ownership, whole-model
  references, and compatible model kinds before the terminal is acquired.
  Tests cover initial/update delivery, dotted model IDs, bounded stream
  eviction with stable retained identities, direct-buffer repair, incompatible
  model kinds, duplicate writers, and explicit front-consumption notification
  accounting. Final gate: 933/933 C++ + 164/164 Python green; warning build,
  core terminal-dependency scan, and diff check are clean.
- Next: assemble, mount, and activate a selected declarative view as the
  standalone RuntimeSession/CLI `run` host. Byte decode policies remain paired
  with the provider/parser follow-up; C++ Windows backend tiers follow the
  mounted POSIX path.

### M4h-9 — Declarative named transform graph (COMPLETE, 935 C++ / 164 Python tests green; M4 ACTIVE)

- Added `config::instantiate_transform_graph`, which starts from the complete
  built-in TransformRegistry, compiles every top-level `transforms` expression
  exactly once under the existing restricted grammar/budgets, and registers
  the result by its deterministic declaration name. Construction is inert and
  failures carry the transform ID and declaration JSON path through
  `TransformConstructionError`; document declarations cannot shadow trusted
  built-ins.
- `instantiate_binding_graph` now accepts the shared immutable transform
  registry rather than always constructing a private built-in-only registry.
  Named document transforms therefore resolve in actual BindingEngine chains,
  and the same registry is ready to be supplied to mounted widgets such as
  ProgressBar formatters by the run host.
- Tests prove deterministic registry construction, built-in preservation,
  named-expression evaluation through a live model-to-widget binding, and
  typed rejection of built-in shadowing/corrupted expressions. Final gate:
  935/935 C++ + 164/164 Python green; warning build, core terminal-dependency
  scan, and diff check are clean.
- Next: assemble, mount, and activate a selected declarative view as the
  standalone RuntimeSession/CLI `run` host, using this registry for both
  bindings and widget formatting.

### M4h-10 — Mounted declarative runtime host (COMPLETE, 944 C++ / 164 Python tests green; M4 ACTIVE)

- Added backend-neutral `config::DeclarativeRuntimeHost`, the complete live
  composition over a fully validated `ConstructionPlan`. Construction owns or
  wires Application, core/custom WidgetRegistry, TagIndex, ChannelHub,
  CommandRegistry/Keymap, FocusManager/Router, compiled Theme/StyleEngine,
  LayoutEngine/FramePipeline, transform/provider/model/widget/binding/command
  graphs, and RuntimeSession without touching the injected Backend. `start`,
  deterministic `run_cycle`, blocking `run`, shutdown requests, diagnostics,
  and typed graph/service accessors form the embedding API.
- RuntimeSession's fixed lifecycle now activates the graph in the required
  order: acquire backend and capabilities; resolve the initial theme/title;
  mount the selected view; drain mount hooks so widget semantic handlers exist;
  install declarative aliases/keymaps; start providers only after bindings and
  channel subscribers exist; drain initial values; establish view focus; and
  commit/note the first frame. Startup failures use the same ordered provider
  stop, tree unmount, and backend restoration path. The host registers working
  `app.quit` and `app.diagnostics_dump` semantic commands, and both names are
  now part of the inert core declarative catalog used by stages 6–10.
- Focus delivery uses new Router in-place dispatch entry points so a
  `focus.request` handler's final `default_prevented` state can actually veto
  the change. All widget, focus, command, provider-state, layout, collapse,
  and lifecycle records converge through routing plus the same owned/injected
  ChannelHub. Reserved emergency commands now execute even when the active
  view has no focused/focusable widget.
- A runnable view currently requires exactly one explicit root; authors wrap
  siblings in `stack`, `dock`, or `overlay`. This avoids inventing an implicit
  layout/focus root where the current schema/spec does not define one. The host
  accepts an injected typed `style::Theme` or uses a minimal compiled default;
  it deliberately does not reinterpret the shallow top-level theme catalog as
  the fuller provisional Theme document while its owning loader specs 11/12
  remain absent.
- WidgetTree lifecycle delivery is now a lossless ordered chained batch (64
  hooks/message) rather than one simultaneous internal-lane post per hook. A
  maximum-size declarative subtree therefore cannot overflow the bounded
  512-message internal lane merely by mounting; liveness guards and visible
  dropped-hook accounting remain intact.
- Tests cover terminal-inert construction, complete model/provider/named-
  transform/binding projection before the first frame, initial focus, live
  diagnostics, declarative keymap shutdown, injected ChannelHub widget-event
  flow, missing/ambiguous views, invalid injected themes, first-frame failure
  restoration, focus mutation visibility, focusless emergency keys, and a
  600-child lossless lifecycle mount. Final gate: 944/944 C++ + 164/164 Python
  green; warning build, core terminal-dependency scan, and diff check are
  clean.
- Next: add the native ANSI/VT executable and expose the stable CLI `run`
  surface over `load_fully_validated_app` plus this host. Byte decode policies
  remain paired with the provider/parser follow-up; C++ Windows backend tiers
  follow the mounted POSIX runner.

### M4h-11 — Native declarative `run` path (COMPLETE, 944 C++ / 167 Python tests green; M4 ACTIVE)

- Added the warning-clean native `avui-run` executable, linked only to the
  separate ANSI/VT target. It parses the currently implemented stable run
  flags (`--set`, `--no-shell`, `--profile`, `--trust`, `--strict`, `--fps`,
  `--ascii`, and `--colors`), executes the complete Table 8.8 validation and
  construction pipeline before terminal acquisition, then hands the clean
  plan to `DeclarativeRuntimeHost` for the blocking single-writer loop
  (AVUI-CLI-002/003/008).
- Run posture now enforces AVUI-CFG-026: no explicit trust flag means the
  effective profile is `restricted` regardless of the document or an
  unaccompanied `--profile`; an explicit stance is attributable, and the
  effective trust, profile, executable/inert classification, and required
  capabilities are printed before any execution. `inspect-only` completes
  validation but refuses execution. Trusted posture receives the published
  allowlisted capability set, matching the existing validation CLI policy.
- CLI values are typed with JSON-first `--set` parsing. `--ascii` selects the
  built-in ASCII glyph set and forces the 8-color tier; `--colors` and `--fps`
  override backend/runtime defaults. Usage errors and environment faults exit
  2, validation/construction/refused-execution failures exit 1, and clean
  termination exits 0. Runtime exceptions are reported only after the
  RuntimeSession restoration path has run.
- Python `avui run` is the stable front door and forwards directly to
  `avui-run`, locating it through `AVUI_RUNNER`, `PATH`, or the repository
  build tree. The bridge inherits terminal streams and propagates the native
  exit code. Python's inert command catalog now includes the host-owned
  `app.quit` and `app.diagnostics_dump` names, closing the cross-runtime
  validation drift found by the first runnable example.
- Added `examples/hello.yaml`, which exercises a static provider, live binding,
  declarative command alias/keymap, focus, rendering, and orderly quit under
  the default restricted posture. A real PTY smoke run rendered the bound
  value, accepted `Ctrl-X`, and emitted the complete alternate-screen/input-
  mode restoration sequence. Non-terminal launch emits no terminal bytes and
  returns environment exit 2.
- The runner intentionally does not advertise theme loading, persistence,
  plugin loading, logs, recording/replay, reload, doctor, or layout inspection
  before their actual mechanisms exist; several are owned by missing spec
  files 11–14. This is a known remaining CLI surface, not a stubbed behavior.
  The executable now builds on POSIX and Windows. The native backend factory
  uses the preferred Console VT tier described under M4i-2 and the semantic
  legacy Console fallback described under M4i-3. The separate M4i-4 ConPTY
  facility is available only to explicit AVUI-hosted child sessions and is
  deliberately not another direct-runner tier.
- Final gate: warning-clean build; 944/944 C++ and 167/167 Python tests green;
  Ruff and strict mypy clean; direct Python/C++ example validation clean;
  native help/unknown-flag/content/environment/inspect-only exit-code tests
  green; core terminal-dependency scan and diff check clean.
- Next: complete the remaining C++ Windows backend tiers without leaking
  platform APIs into `avui_core`; then continue the remaining M4 CLI surfaces
  as their owned runtime mechanisms/specifications become available.
  Reconcile printable text versus single-character declarative hotkeys when
  advancing the input contract: legacy terminals correctly emit printable
  input as `input.text`,
  while the file-07 example currently spells a bare `s` keymap.

### M4i-1 — Windows Job Object process execution (COMPLETE, 945 C++ / 167 Python tests green; M4 ACTIVE)

- Replaced the `_WIN32` `run_process` failure stub with the complete
  AVUI-DAT-014 process-tree path. UTF-8 argv, environment overrides, and cwd
  are converted strictly to UTF-16; argv elements use the Microsoft CRT
  backslash/quote algorithm so empty, spaced, quoted, and trailing-backslash
  values remain exactly one child argument. Explicit `shell: true` is routed
  through `COMSPEC /D /S /C`; non-shell argv never enters `cmd.exe`.
- Children are created suspended with a `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`
  containing only stdin/stdout/stderr, assigned to a fresh Job Object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, and resumed only after assignment.
  Failure to obtain owned tree semantics is a structured spawn failure rather
  than a weaker single-process fallback. Timeout, cancellation, truncation,
  read failure, and unwind terminate the entire job; ordinary return closes
  the job and cannot orphan descendants.
- Windows pipe supervision uses bounded 64 KiB chunks and a 10 ms wait slice,
  preserving the same max-output, incremental stream callback, four stderr
  dispositions, 2 KiB diagnostic head, cancellation, timeout, exit-code, and
  environment-clear behavior as POSIX. No Windows handle/type leaked into the
  public API or any terminal path.
- Added a separate dependency-free `avui_exec_test_helper` so process tests no
  longer depend on `/bin` tools and are runnable unchanged on POSIX and
  Windows. Coverage now includes exact adversarial argv, all stderr modes,
  environment merge/clear, streaming, timeout, cancellation, truncation, and
  a descendant that attempts a delayed sentinel write after its parent is
  killed. The descendant is killed on both POSIX and the Windows Job Object
  path.
- Verification: the normal warning-clean build and all 17 focused Exec tests
  pass on Linux; the Windows production translation unit and helper compile
  warning-clean with MinGW-w64; a statically linked Win64 smoke harness runs
  successfully under Wine, including exact quoted argv, cleared environment,
  explicit `cmd.exe` pipeline execution, timeout, and descendant-kill/no-
  sentinel checks. The full 945/945 C++ and 167/167 Python suites pass; the
  core terminal-dependency scan and diff check are clean.
- M4i-2 completes the preferred VT Console tier, M4i-3 completes the legacy
  fallback, and M4i-4 completes hosted-child ConPTY under AVUI-BCK-009/011.

### M4i-2 — Preferred Windows Console VT terminal tier (COMPLETE, 950 C++ / 167 Python tests green; M4 ACTIVE)

- The direct terminal target and `avui-run` now build on both POSIX and Win32.
  `AnsiVtBackend` selects an inert native transport factory, and the transport
  publishes its backend identity, platform discovery source, cache key, and
  effective input-mode changes through a platform-neutral seam. The Python
  development bridge locates `avui-run.exe` on Windows.
- The Win32 transport owns standard Console handles without exposing any
  Win32 type to `avui_core`. Acquisition is process-exclusive and rollback is
  exact: it verifies Console handles, saves input/output modes and code pages,
  enables VT output (with a compatible newline-mode retry), selects UTF-8,
  enters bounded Console-event input, and restores input before cursor/output
  teardown in the existing fixed shutdown order. Redirected/non-Console
  streams and unavailable VT support fail as typed initialization errors rather
  than silently weakening behavior (AVUI-BCK-001/002/004/005/009).
- A platform-neutral Windows input translator converts `INPUT_RECORD` facts
  into the same bounded VT byte stream consumed by `InputNormalizer`: Unicode
  and surrogate pairs, repeats, named/function keys, modifiers and AltGr,
  SGR-1006 mouse press/release/motion/wheels, focus changes, and coalesced
  resize intent. Console reads are capped at 64 records, pending input at
  64 KiB with a public drop counter, output at 64 KiB per `WriteFile`, and
  waits are explicitly bounded.
  Resize uses native Console records plus the shared 120 ms settle path; it
  does not invent POSIX signals (AVUI-BCK-011/013).
- Capability discovery now accepts typed platform observations in the former
  terminfo layer. The Windows VT transport honestly publishes truecolor,
  cursor/title/focus/SGR-mouse/UTF-8 support and explicitly declines bracketed
  paste, hyperlinks, synchronized output, and enhanced keyboard protocol.
  Its per-user probe cache uses `%LOCALAPPDATA%`, bounded Win32 file I/O,
  reparse-point rejection, flush, and atomic replacement.
- Coverage adds cross-platform tests for exact key/mouse/focus/resize bytes,
  malformed UTF-16, mode gating, overflow accounting, Windows capability
  evidence, and native mode synchronization. Verification is warning-clean:
  950/950 C++ and 167/167 Python tests pass; Ruff and strict mypy pass for the
  Python package; all changed Win32 production/test translation units compile
  with MinGW-w64; and the Win32 probe-cache round trip runs under Wine. The
  core terminal-dependency scan, explicit new-file clang-format check, and
  diff check are clean. Headless Wine cannot furnish real Console handles, so
  acquisition/I/O still merits a real-Windows CI smoke when available.
- This completes only the preferred VT tier of AVUI-BCK-009. M4i-3 adds the
  honest legacy Console API fallback for hosts where VT mode cannot be
  enabled, and M4i-4 adds ConPTY only for explicit AVUI-hosted child sessions.

### M4i-3 — Legacy Windows Console API fallback (COMPLETE, 956 C++ / 167 Python tests green; M4 ACTIVE)

- Added a platform-neutral semantic `LegacyWindowsConsoleBackend`; it consumes
  ordinary Backend transactions directly and never parses or emits ANSI. Each
  successful commit maps the bounded full frame, cursor, and optional title to
  one transport-owned logical transaction. A recoverable write leaves the
  committed shadow untouched, repeated failures escalate through the shared
  typed Backend error policy, and resize continues to use the required 120 ms
  settle path (AVUI-BCK-004/011/012/013).
- The native adapter reserves the Console process-wide, saves the original
  title/colors/input state, creates and activates an alternate Console screen
  buffer, writes `CHAR_INFO` cells with `WriteConsoleOutputW`, follows shifted
  viewport origins for frame/cursor placement, and restores the original
  buffer, title, and input state on every normal or partial-failure path. Raw
  Win32 types remain confined to the separate terminal target
  (AVUI-BCK-005/009).
- Capabilities are intentionally reduced and cannot be upgraded by environment
  hints: at most 16 colors, bold/reverse, cursor visibility/position, title,
  legacy keyboard, and normalized mouse. The tier declines UTF-8/emoji-wide
  output, focus enhancement, paste, enhanced keyboard, links, clipboard,
  cursor shape, and synchronized output. Unsupported multi-scalar or non-BMP
  glyphs become U+FFFD with counters; links are dropped with counters
  (AVUI-BCK-006/007/009).
- VT and legacy transports now share one bounded native Console input and
  acquisition layer: input state is saved/restored exactly, reads are capped
  at 64 `INPUT_RECORD`s, key/mouse/resize records use the existing bounded
  translator/normalizer, and retained overflow accounting survives teardown.
  Legacy input explicitly disables the VT-input flag.
- `make_native_terminal_backend` now selects direct ANSI/VT on POSIX and a
  typed Windows selector on Win32. The selector falls back only for
  `WindowsVtUnavailableError` from rejected VT mode/code-page setup; invalid
  handles, duplicate ownership, and unrelated initialization faults remain
  visible rather than being disguised as capability loss. `avui-run` owns the
  selected Backend polymorphically.
- Coverage adds deterministic platform-neutral tests for reduced discovery and
  input negotiation, style/text/link degradation, clear/frame/title/cursor
  mapping, recoverable shadow semantics, resize/bounds/restoration, full
  RuntimeSession ownership, and exact typed tier selection. Verification is
  warning-clean: 956/956 C++ and 167/167 Python tests pass; all nine affected
  Win32 production translation units and the new conformance test compile with
  MinGW-w64, and a statically linked native-transport construction smoke runs
  under Wine; the core terminal-dependency and diff scans are clean. Headless
  Wine cannot provide Console handles, so alternate-buffer/input runtime I/O
  still merits a native-Windows CI smoke.
- AVUI-BCK-009 now has both direct-host Console tiers. M4i-4 adds the separate
  hosted-child ConPTY facility without routing the ordinary direct runner
  through it.

### M4i-4 — Hosted-child ConPTY sessions (COMPLETE, 961 C++ / 167 Python tests green; M4 ACTIVE)

- Added the handle-free `HostedTerminalSpec`/`HostedTerminalSession` contract
  to the separate native terminal target. It exposes direct UTF-8 argv,
  cwd/environment, initial geometry, bounded raw VT input/output, resize,
  running/exit state, rejected-input accounting, tree termination, and
  idempotent close. It deliberately provides no implicit shell and no bundled
  terminal emulator (D-24; AVUI-BCK-005/009).
- The Win32 implementation dynamically qualifies the Windows 10 ConPTY API,
  creates the two host/pseudoconsole pipe pairs, attaches a suspended child
  through the pseudoconsole process attribute, assigns it to a kill-on-close
  Job Object before resume, and keeps every native handle/startup record out
  of public APIs. Missing ConPTY functions are typed `Unavailable`; resource,
  attribute, spawn, and I/O failures remain distinct instead of being
  misreported as capability loss.
- Synchronous ConPTY pipes are serviced by independent input, output, and
  process-monitor workers. Input enqueue never blocks on a child and rejects
  an over-bound byte string atomically with a saturating counter. Output is
  buffered to a declared bound; overflow is sticky/fatal and terminates the
  owned tree because dropping any VT byte could corrupt future emulator state.
  Reads and waits are bounded/non-blocking at the API, accepted input drains
  before EOF, and child exit closes ConPTY only while the output worker keeps
  draining its final stream.
- Resize calls the owned pseudoconsole directly with validated positive
  Console coordinates. Normal exit, explicit termination, partial startup,
  worker failure, output overflow, and destructor unwind all converge on one
  idempotent teardown: discard unwriteable pending input, terminate the Job
  Object tree (kill-on-close fallback), observe exit, drain or deliberately
  break the output channel, close the pseudoconsole, join workers, then release
  process/pipe/job handles. No path assumes a signal or that AVUI itself was
  launched inside ConPTY (AVUI-BCK-009/011/013).
- Five platform-neutral tests cover closed UTF-8 configuration, atomic input
  backpressure, chunked output/EOF, sticky overflow, and sticky I/O failure.
  Four Windows-only conformance tests cover exact adversarial argv plus an
  explicit cleared environment, interactive child input/output/resize/exit,
  fatal output overflow, idempotent close, and descendant-kill/no-sentinel.
  The same Win64 argv/environment/dialog/resize/tree-kill path runs end to end
  under Wine. Verification is warning-clean: 961/961 C++ and 167/167 Python
  tests pass, all ConPTY production/test/helper translation units compile as
  C++17 with MinGW-w64, explicit formatting/diff checks pass, and the core
  terminal-dependency scan remains empty.
- This completes all three C++ Windows scenarios required by AVUI-BCK-009:
  preferred direct VT, honest direct legacy Console fallback, and ConPTY only
  for hosted children. The next explicit backend gap is AVUI-BCK-010's
  render-once/plain-text path for `TERM=dumb`; Python Windows/VT parity remains
  staged under AVUI-BCK-014.

### M4j-1 — `TERM=dumb` render-once/plain-text runner (COMPLETE, 961 C++ / 168 Python tests green; M4 ACTIVE)

- `avui-run` now accepts `--render-once`, and exact `TERM=dumb` selects the
  same mode automatically instead of attempting interactive terminal
  acquisition. Full source composition, validation, trust/capability checks,
  construction planning, and runtime-host construction still precede backend
  startup, so the degraded path does not create an unvalidated execution seam
  (AVUI-BCK-010, AVUI-CLI-002/003).
- Render-once injects a deterministic 80x24 `HeadlessBackend` with a capability
  profile discovered from the real environment, then uses the ordinary
  `DeclarativeRuntimeHost` startup order. Providers and bindings initialize,
  theme/glyph selection sees the degraded profile, and the first successful
  committed frame is captured as trimmed plain text. The host then performs
  its normal lifecycle-queued ordered shutdown before stdout is written. No
  terminal session is acquired and no ANSI transaction is emitted.
- `TERM=dumb` remains a hard mono/no-cursor profile and `LC_ALL=C` forces the
  ASCII glyph fallback; explicit `--render-once` is also available for pipes,
  files, and other non-terminal consumers without weakening the ordinary
  interactive path. The Python `avui run` bridge exposes the same stable flag.
- Acceptance coverage runs a validated label/progress-bar application both
  explicitly under `xterm-256color` and automatically under
  `TERM=dumb LC_ALL=C`, checking success, readable frame content, ASCII glyphs,
  absence of escape bytes, and the degraded-mode diagnostic. Verification is
  warning-clean: 961/961 C++ and 168/168 Python tests pass; Ruff, strict mypy,
  native clang-format/diff checks, and a C++17 MinGW-w64 compile of the changed
  runner pass. AVUI-BCK-010 is complete together with M4g-1/M4g-4's already
  bounded SSH/tmux/screen discovery and capability fallbacks.
- Next practical M4 slice: expose the existing recorded layout-inspection data
  through `avui explain-layout` with stable text/JSON output (AVUI-LAY-010,
  AVUI-CLI-001/002/007). `config migrate`, `reload`, and record/replay still
  depend on the undrafted owning files 10/13; Python direct Windows/VT remains
  staged under AVUI-BCK-014.

### M4j-2 — Non-executing layout explanation (COMPLETE, 962 C++ / 170 Python tests green; M4 ACTIVE)

- The stable Python CLI now exposes `avui explain-layout <config>` with
  `--widget SELECTOR` and `--format text|json`, and bridges to a native runner
  mode that executes the same complete ten-stage load, validation, security,
  and construction pipeline as `run`. It evaluates declarations under the
  document's selected profile while forcing the tooling non-execution posture:
  providers are constructed inert but never activated, so command, network,
  plugin, and control-plane declarations cannot execute (AVUI-CFG-025/028,
  AVUI-CLI-001/002).
- `FramePipeline` now owns and exposes the `LayoutRecorder` for the final
  settled pass, clears stale data on non-layout and too-small paths, and avoids
  duplicate records during oscillation fallback. `LayoutEngine` records the
  root as well as descendants, so every laid-out widget has its requested
  constraints, measured result, arranged rectangle, overflow decision/cause,
  and source provenance available through the ordinary runtime path
  (AVUI-LAY-010).
- Explanation uses a deterministic 80x24 `HeadlessBackend`, mounts the selected
  real view through `DeclarativeRuntimeHost`, commits its first frame, captures
  the final layout pass, then performs ordinary ordered shutdown. The stable
  JSON shape is `avui.layout-explanation/v1`; its derivation nodes carry the
  five AVUI-CFG-030 fields plus widget identity/type, selection state, and
  children. Source objects contain file/line/column and the complete structured
  import chain. The human pipe table serializes those same five field objects
  compactly, and acceptance coverage proves exact field equivalence.
- `--widget` compiles through the shared bounded style-selector implementation.
  Matching descendants retain their ancestor path, while matching ancestors
  retain their subtree; invalid selectors are usage failures (exit 2) and a
  valid selector with no laid-out match is a content failure (exit 1). No
  escape sequences are emitted in either format.
- Acceptance coverage uses an imported trusted document containing a hostile
  command provider and proves that neither JSON, text, filtered, nor error
  paths create its sentinel file. It also pins include provenance, deterministic
  geometry, root/container derivation causes, text/JSON equivalence, selector
  behavior, full-pipeline invalid-document rejection, and the CLI exit-code
  split. Verification is warning-clean: 962/962 C++ and 170/170 Python tests
  pass; Ruff, strict mypy, native clang-format/diff checks, a C++17 MinGW-w64
  runner compile, and the core terminal-dependency scan all pass.
- Next practical M4 slice: audit and implement the read-only `avui doctor`
  report from the already typed capability, backend, path-permission, and
  security seams (AVUI-CLI-007/011), without inventing the undrafted file-14
  security-matrix details. `config migrate`, `reload`, and record/replay remain
  gated on their undrafted owning files; Python curses/VT remains required for
  the Python core path.

### M4j-3 — Read-only environment doctor (COMPLETE, 963 C++ / 172 Python tests green; M4 ACTIVE)

- The stable Python CLI now exposes `avui doctor` with repeatable
  `--plugin-path PATH` and `--format text|json`, and delegates to a config-free
  native tooling mode. The schema-versioned `avui.doctor/v1` report always
  carries exactly the five
  AVUI-CLI-011 checks — `terminal.capabilities`, `backend.availability`,
  `paths.permissions`, `plugins.hygiene`, and `secrets.reachability` — with a
  status, summary, structured details, and suggested remediations. The human
  form emits the same check data and compact detail objects; producing a
  degraded report is a successful diagnostic operation, while usage/startup
  and output faults retain exit 2 (AVUI-CLI-003/007/011).
- The ANSI/VT module now publishes a typed, side-effect-free native-terminal
  inspection seam. POSIX observes `isatty`, size, terminfo, and the existing
  layered capability discovery without acquiring the terminal; Windows reads
  Console handles, dimensions, code page, and current VT mode without changing
  a Console mode. Both enumerate the always-usable headless backend and honest
  current interactive-tier readiness. A real PTY test proves dimensions and
  capabilities are reported while termios and descriptor flags remain exactly
  unchanged.
- Config/state checks follow the platform's standard user bases (absolute XDG
  config/state roots with HOME fallbacks on POSIX; APPDATA/LOCALAPPDATA with
  USERPROFILE fallbacks on Windows). Existing targets are checked for directory
  type, effective read/write/search access, ownership, and broad-write bits;
  absent targets are checked through their nearest existing ancestor without
  creating anything. Invalid relative XDG roots are surfaced rather than
  silently treated as healthy.
- Every supplied plugin path is normalized and checked for existence,
  directory/read/search usability, and the spec-pinned prohibition on group- or
  world-writable paths. An empty plugin-path set is reported as
  `not-configured`, not fabricated. The standalone CLI likewise has no process-
  wide secret provider to contact, so reachability is truthfully
  `not-configured` with `probe_performed: false` and remediation; doctor never
  resolves or exposes a secret and invents no provider protocol ahead of the
  undrafted security file.
- Degraded-environment acceptance pins `TERM=dumb`, unusable config/state base
  files, a world-writable plugin directory, a missing plugin directory, all
  five JSON checks, text/JSON field equivalence, missing-runner exit 2, absence
  of escape bytes, and an exact before/after tree/content/mode snapshot proving
  that doctor neither repairs nor rewrites anything. Verification is
  warning-clean: 963/963 C++ and 172/172 Python tests pass; Ruff, strict mypy,
  native clang-format/diff checks, C++17 MinGW-w64 compiles of the report,
  runner, and
  Windows inspection path, and the core terminal-dependency scan all pass.
- Next practical M4 slice: implement the injected runtime secret-provider
  integration and point-of-use `${secret:provider/path}` resolution required by
  AVUI-CFG-020, then let doctor perform real reachability probes whenever such
  a provider is configured. Keep the file-14 permission/redaction policy as an
  injected boundary rather than guessing its still-undrafted matrix.

### M4j-4 — Injected point-of-use secret providers (COMPLETE, 986 C++ / 172 Python tests green; M4 ACTIVE)

- Added the backend-neutral `secrets::SecretProvider` integration boundary
  with closed error spellings and value-free diagnostics. Its short-lived
  `SecretResolver` enforces 32-reference, 128-byte provider, 1 KiB path,
  64 KiB value, and 1 MiB expanded-string ceilings; validates UTF-8/NUL
  safety; caches one reference only within the current operation; never
  recursively scans a resolved value; contains provider exceptions; and wipes
  result, cache, resolved-value, and partial-output storage when released
  (AVUI-CFG-019/020).
- Runtime provider services now share ownership of the injected integration.
  Core command, command-stream, and file consumers receive it directly;
  trusted callable resolvers and plugin factories receive the same service
  alongside the original opaque declaration. Core no longer applies its own
  field-consumption adapter to plugin-owned declarations, and no construction,
  normalization, inspection, or tooling path expands a secret reference.
- Command resolution occurs on the bounded process worker at each run/spawn,
  across argv or explicit shell text, cwd, and environment values. One scanner
  handles original `{params.name}` and `${secret:provider/path}` expressions
  in source order without rescanning substitutions; explicit-shell values are
  quoted exactly once. Missing integrations, malformed references, backend
  failures, sandbox exceptions, and execution callback exceptions become
  stable failures without invoking or exposing backend text. Cancellation is
  checked around resolution, sandbox wrappers are copied before asynchronous
  use, and a blocking secret backend cannot block the UI writer.
- Every value resolved for a command operation is added to an exact-value
  redaction policy before stdout/stderr, parser errors, or sandbox diagnostics
  can cross back to lane 2. The JSON pass covers string values, object keys,
  and non-string primitive spellings; command streams retain at most the
  longest-secret-minus-one raw bytes so values split across arbitrary chunks
  are masked before parsing. Parsed records are scrubbed again before they can
  enter a model or snapshot boundary. Generated masks are not recursively
  rescanned.
- File paths resolve afresh for each read/tail sweep, while all metadata and
  diagnostics retain only the declarative reference spelling. File contents
  are exact-value scrubbed before delivery, and tail rotation uses device/inode
  identity rather than persisting the resolved path. The last identity remains
  intact across a transient resolution/path failure, so recovery against a new
  file restarts at offset zero.
- Doctor retains its exact standalone `not-configured` behavior, but an
  embedding can now inject a provider for deterministic, deduplicated,
  64-provider-bounded read-only reachability probes. Enumeration/probe
  exceptions and invalid names map to closed statuses, and doctor never calls
  `resolve` or handles a secret value (AVUI-CLI-011).
- Failure-injection and acceptance coverage pins per-operation caching,
  non-recursion, malformed/oversize inputs, partial-output wiping, missing
  integration without execution/filesystem access, real argv/env/cwd and
  shell behavior, UI nonblocking, sandbox redaction, stream chunk boundaries,
  plugin/callable propagation, file-tail recovery, and doctor probe isolation.
  Verification is warning-clean: 986/986 C++ and 172/172 Python tests pass;
  Ruff and strict package mypy pass; all eight changed production translation
  units compile as C++17 under MinGW-w64; and the changed-core terminal-
  dependency and diff scans are clean.
- Next: audit the remaining ungated core-1.0 requirements and take the next
  smallest complete slice. Theme/style-only hot reload (AVUI-CFG-022) is the
  leading known gap; broader reload, record/replay, persistence, and the
  security matrix must remain behind their missing file-10/13/14 contracts.

### M4j-5 — Theme/style-only live reload (COMPLETE, 992 C++ / 173 Python tests green; M4 ACTIVE)

- Split the safe bounded YAML 1.2/JSON front end into schema-neutral
  `parse_data_source`/`load_data_source` and application-schema wrappers.
  Separately versioned pure-data documents now reuse the same UTF-8, closed-
  tag, duplicate-key, depth/node/byte, provenance, and environment/content
  fault rules without being forced through `avui.app/v1`. Every parse result
  carries a deterministic FNV-1a byte fingerprint used only as a watcher
  change detector, never as a security or content identity (AVUI-CFG-003/005).
- Added `config::load_theme_file`: it accepts safe YAML or JSON with the exact
  existing `avui.theme/v1` identifier, converts structural exceptions and
  style-compiler diagnostics into the common value-based diagnostic contract,
  compiles selectors against an immutable type-registry snapshot, and supports
  a persistent ASCII glyph override. Initial theme-file I/O and compilation
  happen during inert host construction before backend acquisition; missing
  files remain environment faults and invalid documents remain content faults.
- Added a one-document `ThemeFileWatcher` with a private one-thread/one-slot
  executor by default or injected shared executor. Monotonic scheduler polling
  only submits bounded work; reads, safe parsing, and theme compilation never
  run on the UI writer. One check may be in flight, intervening ticks coalesce
  to one rescan, unchanged fingerprints do not bump the theme epoch, executor
  and runtime-queue rejection are counted/retried, and shutdown invalidates all
  queued/worker callbacks without raw-owner dereference (AVUI-RUN-040).
- Worker results cross back only through one `Lane::Internal` callback. A valid
  result swaps the compiled StyleEngine theme, drops its cache, increments its
  epoch, promotes the frame pipeline to full damage, and repaints on the next
  eligible frame. Parse, I/O, structural, or semantic failures only record
  bounded diagnostics and retain the previous theme/epoch; identical failures
  are not spammed, and a later valid edit recovers without restarting. Both
  watcher-level and host-level diagnostic observers are exception-contained,
  so even a throwing observer cannot turn a failed reload into lifecycle
  teardown (AVUI-CFG-022, AVUI-STY-007).
- `DeclarativeRuntimeHost` now owns the selected external theme and watcher
  across the normative enter-loop/cancel-workers lifecycle, exposes the live
  StyleEngine for embedding inspection, rejects conflicting injected/file
  themes off-terminal, and preserves `--ascii` across every later reload
  instead of replacing the selected theme with a synthetic one.
- Added the stable `--theme NAME|PATH` spelling to the native runner and Python
  bridge. A declared name selects either inline theme data (`styles` is the
  `avui.theme/v1` body plus declaration-level tokens/name/version) or an
  external file; named relative paths resolve from their provenance-bearing
  source file, including imported declarations. An unmatched spelling is an
  explicit path. Initial malformed themes exit 1, missing/unreadable paths
  exit 2, and valid file themes become live-watched. `--theme` remains rejected
  by tooling modes where Table 8.11 does not apply (AVUI-CLI-003/008).
- Acceptance/failure-injection coverage pins YAML loading, byte bounds through
  the shared parser, ASCII persistence, queue-only delivery, unchanged-file
  suppression, invalid-edit preservation, throwing diagnostic observers,
  recovery/repaint, off-terminal initial failure, named inline/file selection,
  relative path resolution, and content/environment exit codes. Verification
  exposed and fixed two latent structured-lifetime defects: provider/binding
  managers no longer dereference application-owned child scopes after root
  teardown, and removing a binding retires its scope cleanup before destroying
  the binding. The same sanitizer audit fixed three temporary-backed
  `string_view` slices in TextView/TextArea and corrected test
  fixtures whose injected models/channels/async gates did not satisfy their
  documented owner-lifetime contracts (AVUI-RUN-035/036).
- Final verification is warning-clean: 992/992 C++ and 173/173 Python tests
  pass; the monolithic 948-test C++ binary passes under AddressSanitizer; the
  runtime-host hot-reload acceptance passes 200 consecutive CTest runs; Ruff
  and strict package mypy pass; all eight changed production translation units
  compile as C++17 with the MinGW-w64 POSIX-thread toolchain; native-runner
  format/diff checks and the changed-core terminal-dependency scan are clean.
- Next: re-audit the remaining ungated core-1.0/stable-1.0 surface and take the
  smallest complete slice. `config migrate` is the leading CLI candidate if
  the current single-version contract is sufficient to implement it honestly;
  explicit broad `reload`, record/replay, persistence/state, MCP/AHP, and the
  security matrix remain gated by missing files 10/13/14 and must not be
  invented from their flag spellings alone.

### M5a-1 — Named live/frozen selection sets (COMPLETE, 1001 C++ / 173 Python tests green; M5 ACTIVE)

- The post-M4 CLI audit found that `config migrate` cannot yet be implemented
  honestly. The published configuration contract has only `avui.app/v1`, no
  second schema revision or pure transform chain, and no normative destination
  naming/`--out` rule for migration. An identity rewrite would falsely claim
  the migration chain report required by AVUI-CLI-005. Leave migration gated
  until a second version and destination contract exist; never mutate input or
  invent a v1-to-v1 migration (AVUI-CFG-012, AVUI-CLI-005).
- Added the Application-scoped `tags::SelectionManager` and immutable-identity
  `tags::SelectionSet` objects. Exactly one manager may claim an Application at
  a time, so stable set IDs and author names cannot be split across competing
  registries. Duplicate ID/name diagnostics include both existing and incoming
  claimants; convenience `live`/`freeze` creation uses the authored name as the
  stable ID, while the full API keeps Schema 9.1's distinct `id`/`name` fields.
- Selection creation compiles only through `compile_widget_targeting`, stores
  its normalized query, stamps the Application sequence and injected monotonic
  clock, canonicalizes `avui://app/{app}/selection/{set}`, and rejects invalid
  UTF-8 names. Member addresses come from an injected widget-address resolver
  to keep the tag core independent of WidgetTree, then are parsed and required
  to identify the exact selected widget in the same Application before their
  canonical form is stored (AVUI-TAG-016, AVUI-CTL-003/004/007).
- Frozen sets capture stable widget IDs, addresses, global preorder ranks, and
  reasons once; their generation/revision/membership never change. Later
  unmounts remain visible in the member list, partition current stats into
  `matched` and `dangling`, and are therefore ready for the group-operation
  layer to skip rather than fail. Live sets with index-only predicates
  re-resolve lazily at most once per tag-index generation; state-sensitive
  predicates re-evaluate on observation because focus/interaction state may
  change without an index generation. Both update ranks/reasons/order and bump
  revision exactly when identity membership changes—not for an irrelevant tag
  mutation, provenance-only duplicate assignment, or reorder of the same IDs
  (AVUI-TAG-017, AVUI-DOM-007/008).
- `Matcher::match_reasons` now returns deduplicated positive atom descriptions
  in expression order. Negated filters stay out of mixed-query reasons, so the
  worked `prod,!deprecated` case records `tag:prod`; a purely negative query
  falls back to its normalized expression description so every member remains
  explainable. `TagIndex` now exposes mounted-ID lookup and global document
  rank, and each selection retains its latest query plan for inspector/devtools
  consumers (AVUI-TAG-018; AVUI-TAG-015 plumbing).
- `SelectionSet::to_json` emits exactly Schema 9.1 (`avui.selection/v1`) with
  deterministic member order and all creation, revision, generation, member,
  reason, rank, and stats fields. The missing file-13 devtools overlay and
  file-10 control-plane transport are still extension consumers; do not invent
  their UI/protocol contracts. The selection core exposes all required data
  without depending on either gated subsystem.
- Clang sanitizer construction exposed two pre-existing portability defects:
  command argument validation no longer captures a structured-binding name in
  a lambda (not portable in the C++17 floor), and `LayoutRecorder` now has a
  class-consistent forward declaration, avoiding a Microsoft-ABI tag mismatch
  warning. Neither changes runtime semantics (AVUI-CPP-001).
- Nine new conformance tests cover exact schema/address/creation stamps,
  document ranks and reasons, frozen dangling behavior, live generation and
  exact revision accounting, same-membership reordering, duplicate claimants,
  single-registry ownership/release, invalid queries/UTF-8/resolver addresses,
  cross-Application/object-class rejection, and one-pass percent encoding.
  Final verification is warning-clean: 1001/1001 C++ and 173/173 Python tests
  pass; the 22 relevant selection/Application/command tests pass under ASan +
  UBSan with leak detection; Ruff and strict mypy pass; all five changed
  production translation units compile as C++17 with MinGW-w64's POSIX-thread
  toolchain; diff and changed-core terminal-dependency scans are clean.
- Next: implement the smallest complete group-operations subset atop stable
  selection membership, beginning with the uniform structured result and the
  total show/hide/collapse plus enable/disable operations (AVUI-TAG-019 and the
  applicable Table 9.8 rows). Keep command invocation, provider refresh,
  export/snapshot, and external-capability enforcement separated where their
  file-10/13 contracts are still absent.

### M5a-2 — Uniform group-operation results and total state operations (COMPLETE, 1008 C++ / 173 Python tests green; M5 ACTIVE)

- Added `tags::GroupOperations` for both ephemeral widget-targeting queries
  and named selection sets. Every call resolves and copies stable widget IDs
  and canonical addresses in document order before applying effects, so an
  operation whose predicate is changed by its own first mutation still acts on
  the complete invocation snapshot (AVUI-TAG-019, AVUI-DOM-007/008).
- Added `GroupResult` with exact `requested`/`applied`/`skipped`/`failed`
  accounting and ordered per-target `address`, status, stable code, and message
  records, plus deterministic JSON projection. Every resolved target is
  represented exactly once; frozen dangling members are skipped with
  `tag.group.target_unmounted`, address/identity mismatches and caught target
  exceptions fail only that record, and later targets continue. Invalid common
  values and invalid widget-targeting queries are rejected before any mutation
  (AVUI-TAG-019).
- Implemented the complete Table 9.8 visibility and enablement rows:
  `show`/`hide`/`collapse`, `enable`/`disable`, and their typed setters work for
  either a query or selection. Successful idempotent assignments still count
  as applied because the requested total state was established. The operations
  delegate to the Widget dimension setters, retaining normal layout/style
  invalidation and deterministic relocation when a focused target is hidden or
  disabled.
- Corrected live-selection cache semantics discovered by the new operations.
  `Matcher::observes_runtime_state` detects pseudo-state predicates; live sets
  containing them re-query on each observation even when the TagIndex
  generation is unchanged. This covers enablement, focus, availability,
  hover, and declared interaction projections without coupling the tag index
  to every state producer, while index-only live sets retain the
  once-per-generation fast path (AVUI-TAG-017).
- External-agent capability checks are intentionally not present in this local
  application-authority API. Their exact grants and operation envelope belong
  to missing file 10; adding guessed policy here would make later adapters
  inconsistent. Provider refresh, command invocation, export/snapshot, and
  inspector transport remain separated for the same file-10/13 ownership
  reason.
- Clang's warning pass also removed seven redundant lambda captures from
  Label, TextView, and TextArea observers/handlers. This is a no-semantics
  C++17 portability cleanup; the relevant widget suites remain green
  (AVUI-CPP-001).
- Seven conformance tests cover frozen dangling accounting, exact result JSON,
  query and selection overloads, stable document-order snapshots, all state
  aliases, same-generation pseudo-state refresh, focus relocation, per-target
  address failure isolation, request-wide preflight, and the required live
  TagIndex seam. Final verification is warning-clean: 1008/1008 C++ and
  173/173 Python tests pass; 39 relevant selection/group/Label/TextView/TextArea
  tests pass under ASan + UBSan with leak detection; Ruff and strict mypy pass;
  all six changed production translation units compile as C++17 with the
  MinGW-w64 POSIX-thread toolchain; diff and changed-core terminal-dependency
  scans are clean.
- Next: implement heterogeneous batch property assignment with per-target
  declaration/type/normalization validation and atomic target-local mutation
  (AVUI-TAG-020). Focus-first-eligible (AVUI-TAG-021) can follow on the same
  structured engine; file-10/13-owned operations remain gated as above.

### M5a-3 — Heterogeneous atomic batch property set (COMPLETE, 1012 C++ / 173 Python tests green; M5 ACTIVE)

- Added `GroupOperations::set_property` for both query and named-selection
  targets. The operation uses the same stable document-order snapshot and
  exact per-target accounting as the state operations, then validates each
  target against its own declared reactive-property type and normalizer
  (AVUI-TAG-020).
- Missing declarations are skipped with `tag.group.property_missing`;
  conversion or normalization failures use `tag.group.property_invalid`;
  rejected observer notification uses `tag.group.property_rejected`; and an
  unexpected target-local exception fails only that record. Later targets
  continue in every case, while changed and already-equal assignments both
  count as applied because the requested property state is established.
- Extended the type-erased reactive-property contract with runtime JSON
  assignment and rich changed/unchanged/rejected status. Runtime group
  assignment deliberately bypasses `config_eligible` while reusing the
  declaration's conversion, normalization, equality, observer, and
  invalidation path; declarative assignment retains its existing eligibility
  gate and diagnostics.
- Property mutation is atomic at the target boundary: conversion and
  normalization complete before storage, detected notification cycles/depth
  reject and roll back, and observer exceptions restore the prior property
  value. Notify-stack cleanup is RAII-based, so a throwing observer cannot
  poison later assignments.
- Four focused conformance tests cover heterogeneous declarations, missing
  properties, config-ineligible runtime assignment, target-specific
  normalization failure, observer-exception rollback and continued targets,
  rich statuses, idempotence, and request-wide empty-name preflight. Final
  verification is warning-clean: 1012/1012 C++ and 173/173 Python tests pass;
  all 27 relevant group/property tests pass under ASan + UBSan with leak
  detection; Ruff and strict mypy pass; five relevant production translation
  units compile as C++17 with the MinGW-w64 POSIX-thread toolchain; diff,
  placeholder, and changed-core terminal-dependency scans are clean.
- Next: implement focus-first-eligible for query and selection targets with
  active-scope eligibility and deterministic no-match diagnostics
  (AVUI-TAG-021). Command invocation, provider refresh, export/snapshot, and
  external-agent capability enforcement remain gated on their missing
  file-10/13 contracts.

### M5a-4 — Focus first eligible group member (COMPLETE, 1015 C++ / 173 Python tests green; M5 ACTIVE)

- Added `GroupOperations::focus_first_eligible` for both query and named
  selection targets. It consumes the same stable document-order snapshot as
  the other group operations and delegates eligibility to the central
  `FocusManager`, preserving the full mounted/effectively-visible/enabled/
  available/in-active-scope/focusable tuple (AVUI-TAG-021, AVUI-FOC-002).
- Ineligible members before the chosen target are skipped with
  `tag.group.focus_ineligible`; the first eligible member is focused through
  the sole cancellable `request_focus` path; and remaining members are
  accounted as `tag.group.focus_not_selected`. A veto fails the chosen target
  with `tag.group.focus_rejected`, leaves focus unchanged, and does not bypass
  that veto by trying a later target. Stable-ID dangling/address failures
  retain the uniform AVUI-TAG-019 handling.
- An active focus scope with a root is a request-wide precondition. When an
  active scope exists but no resolved member is eligible (including an empty
  group), the operation reports zero applied, leaves the current focus
  unchanged, and emits exactly `tag.group.no_eligible_focus` through the
  WidgetTree diagnostic sink.
- Three focused conformance tests cover every eligibility dimension,
  out-of-scope members, document order versus `tab_index` traversal order,
  query and frozen-selection overloads, complete skipped/applied accounting,
  empty and all-ineligible diagnostics, missing-scope preflight, and a
  cancelled focus request. Final verification is warning-clean: 1015/1015 C++
  and 173/173 Python tests pass; all 25 relevant group/focus tests pass under
  ASan + UBSan with leak detection; Ruff and strict mypy pass; the three
  relevant production translation units compile as C++17 with the MinGW-w64
  POSIX-thread toolchain; clang-format, diff, placeholder, and changed-core
  terminal-dependency scans are clean.
- Next: implement the fully specified apply/remove style-class Table 9.8 rows
  with code provenance, whole-request tag validation, idempotence, and normal
  style invalidation. The export/snapshot half of AVUI-TAG-023 and command/
  external-capability surfaces remain gated on missing file-10/13 contracts.

### M5a-5 — Apply/remove style-class group rows (COMPLETE, AVUI-TAG-023 partial; 1017 C++ / 173 Python tests green; M5 ACTIVE)

- Added `apply_style_class` and `remove_style_class` for query and named
  selection targets. Raw class tags normalize once and pass the full tag
  grammar plus reserved-namespace assignment validation before target
  resolution, so an invalid common value rejects the whole request without
  mutating any member (Table 9.8, AVUI-TAG-003/004/023).
- Application attaches exactly `Provenance::Code`; removal removes only that
  authority's assignment and preserves matching config/theme/plugin
  assignments (AVUI-TAG-005/023). Repeated apply/remove calls are successful
  idempotent operations, with no redundant TagIndex generation bump or style
  invalidation when the requested assignment state already holds.
- The operations reuse `Widget::assign_tag`/`unassign_tag`, keeping mutation
  and the mounted TagIndex update in the same UI-thread step and routing real
  STYLE invalidation through the existing WidgetTree/StyleEngine path. The
  integration test proves that applying the class changes resolved theme
  color, removal restores the default, a theme-owned assignment survives, and
  a self-invalidating removal query still processes its stable snapshot.
- The optional AVUI-TAG-006 derived-tag capability is not advertised or
  implemented in this runtime, so there are no registered derived tag names
  that this API could accept. If that optional capability is introduced, its
  registry must extend the shared assignment validator so every assignment
  surface—not only group operations—rejects derived names read-only.
- Two focused conformance tests cover normalization, both target overloads,
  code provenance, multi-authority survival, exact generation accounting,
  idempotence, live restyle, stable self-mutating query behavior, and whole-
  request lexical/reserved-namespace rejection. Final verification is
  warning-clean: 1017/1017 C++ and 173/173 Python tests pass; all 29 relevant
  group/tag/style tests pass under ASan + UBSan with leak detection; Ruff and
  strict mypy pass; five relevant production translation units compile as
  C++17 with the MinGW-w64 POSIX-thread toolchain; clang-format, diff,
  placeholder, and changed-core terminal-dependency scans are clean.
- AVUI-TAG-023 remains partial only because its export-model and snapshot-
  state clauses belong to missing file 13. M5a-6 and M5a-7 below subsequently
  complete the local command and provider-refresh rows without inventing the
  missing external capability or persistence contracts.

### M5a-6 — Local group command invocation (COMPLETE locally, AVUI-TAG-022 external-capability clause gated; 1019 C++ / 173 Python tests green; M5 ACTIVE)

- Added `GroupOperations::invoke_command` for query and named-selection
  targets. Command name plus merged alias/fixed/invocation arguments are
  resolved and schema-validated once through the new handler-free
  `CommandRegistry::validate_invocation` seam before any enablement predicate
  or handler executes; an unknown command, invalid alias/arguments, empty
  name, or missing registry rejects the whole request.
- Extended `CommandContext` with optional `group_member` metadata containing
  the stable target address, document rank, and named selection-set address
  required by AVUI-TAG-022. Query calls carry the current document rank and
  no selection address; selection calls retain the captured member rank and
  canonical `avui://.../selection/...` address. The original stable member
  metadata survives even when a declarative alias intentionally overrides
  the ordinary command target.
- Each mounted, address-consistent target invokes through the existing
  command registry, so enablement is evaluated before its handler and handler
  precedence, argument redaction, correlation events, exception containment,
  and async lifecycle stay centralized. Completed and pending invocations are
  applied; disabled targets are skipped with `tag.group.command_disabled`;
  failed/cancelled/unavailable outcomes fail only their own ordered record;
  later targets always continue (AVUI-TAG-019/022, AVUI-CMD-001/002).
- Two focused conformance tests cover frozen-selection and query contexts,
  target address/rank/set-address fidelity, typed args, widget-local
  enablement without handler execution, completed/pending results, thrown-
  handler containment, later-target continuation, complete accounting, and
  request-wide registry/name/command/schema preflight. Final verification is
  warning-clean: 1019/1019 C++ and 173/173 Python tests pass; all 30 relevant
  group/command tests pass under ASan + UBSan with leak detection; Ruff and
  strict mypy pass; five relevant production translation units compile as
  C++17 with the MinGW-w64 POSIX-thread toolchain; diff, placeholder, and
  changed-core terminal-dependency scans are clean.
- This API is explicitly local application authority. AVUI-TAG-022 remains
  partial only for externally initiated capability enforcement, whose grant
  shape belongs to missing file 10. M5a-7 below adds the provider manual-
  refresh contract and reverse binding traversal together with the group row,
  preserving overlap/staleness policy and per-member accounting.

### M5a-7 — Local group provider refresh (COMPLETE locally, external provider-execution capability gated; 1024 C++ / 173 Python tests green; M5 ACTIVE)

- Added a first-class manual-refresh contract to the provider runtime.
  `ProviderRefreshResult` distinguishes accepted, overlap-skipped, and failed
  requests. Ordinary pull providers cancel their pending schedule, acquire
  immediately through the existing poll/outcome/FSM path, and report sync
  degraded/error outcomes; `ProviderManager::request_refresh` starts CREATED
  providers and restarts STOPPED providers before requesting acquisition.
  Push/self-scheduled providers that have no honest on-demand acquisition
  contract fail without being started or otherwise mutated (AVUI-DAT-002/006).
- `CommandProvider` overrides manual refresh through the same `run_due` path
  used by its scheduler. Skip, depth-one queue/collapse, capped parallel, kill,
  and bounded-executor rejection therefore keep their existing Table 7.10
  behavior and counters; no second overlap implementation was introduced
  (AVUI-DAT-019). Base pull refresh retains retry/probe recovery and
  `stale_after` scheduling because it executes through `handle_outcome`.
- Added `BindingEngine::provider_ids_bound_to_widget`, a deterministic reverse
  dependency walk over active bindings. It follows direct and transitive
  provider -> model/widget -> widget paths, respects one-way,
  one-way-to-source, and two-way direction, treats ancestor/descendant value
  paths as dependencies without conflating sibling paths, excludes detached
  bindings, and returns shared upstream providers once in sorted ID order.
- `WidgetTree` now receives non-owning binding/provider runtime services; the
  declarative host wires the already-owned graphs into the tree. Added
  `GroupOperations::refresh_providers` for query and named-selection targets.
  Missing runtime services reject the request before acquisition; each mounted
  stable-address target resolves its providers independently; members without
  one are skipped; provider exceptions and refresh failures are contained;
  provider messages are retained in the target record; and shared providers
  are refreshed once per group request while every original member still gets
  exactly one ordered record (Table 9.8 / AVUI-TAG-019, AVUI-DAT-004).
- Conformance coverage pins CREATED start, STOPPED restart, sync failure
  reporting, unsupported push behavior, command overlap reuse, transitive
  path-selective reverse lookup, detached-binding exclusion, query and frozen-
  selection group calls, shared-provider deduplication, mixed applied/skipped/
  failed accounting, and missing-service preflight. Final verification is
  warning-clean: 1024/1024 C++ and 173/173 Python tests pass; all 21 relevant
  group/provider/binding/overlap tests pass under ASan + UBSan with leak
  detection; Ruff and strict mypy pass; all six affected production
  translation units compile as C++17 with the MinGW-w64 POSIX-thread
  toolchain; diff, placeholder, and changed-core terminal-dependency scans are
  clean.
- This group API is local application authority. The general §9.5 external-
  initiator rule still requires a provider-execution capability, whose grant
  and control-plane shape belong to missing file 10. Export/snapshot rows stay
  gated on missing file 13; the filtered-inspector row needs the devtools
  service contract rather than a local stand-in.

### M5a-8 — Shared selector-consumer parity (COMPLETE, 1025 C++ / 173 Python tests green; M5 ACTIVE)

- Added committed `cpp/tests/tags/data/consumer_parity.jsonl` coverage for the
  common tag/type/ID/state surface and one shared driver that runs every row
  through the direct testing matcher, the live `TagIndex` diagnostics/devtools
  query path, the style-selector adapter, and event-channel combined selectors.
  Successful membership remains in canonical document order, while shared
  warning and error codes are checked across all compiling consumers
  (AVUI-TAG-024).
- The audit confirmed that style compounds delegate to `tags::compile_query`,
  channels delegate to `tags::compile_combined`, and index queries execute the
  resulting immutable `Matcher`; no consumer owns a second tag grammar or
  matching implementation. The parity corpus covers 12 representative cases,
  including registered/unknown types, compact conjunctions, pseudo-states,
  and a rejected unknown state, with shrink guards for all three outcome
  classes.
- Fixed one real consumer drift exposed by the corpus: `ChannelHub::subscribe`
  accepted a selector carrying a lint warning but discarded its diagnostics.
  Successful subscriptions now retain shared compiler warnings, while compile
  errors and the independent keyboard-channel rejection continue to surface
  normally.
- AVUI-TAG-025's required legacy mapping is already normative in file 08 Table
  9.10. A repository audit found no legacy `get_win_by_tag`, `wprint`, panel-
  mutation, or linear-scan shim to repair; the optional compatibility shim is
  intentionally not introduced. Its migration-fixture acceptance method is
  owned by missing file 15 and therefore remains a future conformance gate,
  not a reason to invent legacy application APIs now.
- AVUI-TAG-026 remains explicitly gated. File 08 pins the four series,
  membership-at-emission attribution, independent overlap accounting, the
  32-query limit, and fixed-window counter constraint, but assigns emission,
  storage, sampling, export, and devtools mechanics to missing file 13 and the
  query/control surface to missing file 10. Implementing a window lifecycle or
  public telemetry service before those contracts exist would create the very
  private semantics AVUI-TAG-024 forbids.
- Final verification is warning-clean: 1025/1025 C++ and 173/173 Python tests
  pass; all 12 relevant parity/channel/style/core-corpus tests pass under ASan
  + UBSan with leak detection; Ruff and strict mypy pass; the affected
  production translation unit compiles as C++17 with the MinGW-w64 POSIX-
  thread toolchain; diff, placeholder, and changed-core terminal-dependency
  scans are clean. The isolated sanitizer and cross-compiler temporary
  directories were removed after verification.

### M5b-1 — Staged form controls (COMPLETE, AVUI-WID-023; 1031 C++ / 174 Python tests green; M5 ACTIVE)

- Added backend-neutral `Checkbox`, `RadioGroup`, and `Toggle` built-ins with
  live, bounded property declarations for their complete §6.3.1 contract.
  Boolean controls expose checked/label/command/invalid/disabled; radio groups
  add canonical bounded options and value. Checked/value are serializable and
  have explicit persistence-field declarations. The registry now owns 15
  built-in factories and matching C++/Python config-schema documents.
- All Space and pointer activation converges through `form.toggle` or
  `form.select_option`. An optional bound state-change command receives the
  proposed value before mutation; immediate disabled, unknown, cancelled, or
  failed dispatch preserves the prior state and emits a widget diagnostic.
  Accepted changes emit the newly registered `form.value_changed` event with
  previous/current value and correlation metadata. Key repeat is still
  consumed by the shared router without a second activation.
- Each `RadioGroup` owns its `RadioSelectionModel`; values are unique and
  bounded, options are capped at 1,024, directional navigation skips disabled
  options, programmatic value changes keep the cursor coherent, and pointer
  rows use that same model and semantic command. No global ID lookup or cross-
  group state exists. Rejected option replacement is atomic.
- Checkbox/radio/switch roles, checked/name/enabled/invalid accessibility
  projections, semantic style roles and parts, and glyph-distinct indicators
  are inspectable. ASCII paint distinguishes unavailable, invalid, disabled,
  cursor, and checked states without relying on color, including combined
  invalid+disabled state.
- The generated closed profile matrix remains conservative per Table 8.6:
  baseline profiles reject these staged controls, while `trusted` (the full
  registered catalog) admits all three. C++ and Python typed registries,
  config fragments, command catalogs, focusability metadata, generated
  artifacts, profile-denial tests, and live runtime construction agree.
- Final verification is warning-clean: 1031/1031 C++ and 174/174 Python tests
  pass; 10 focused form/registry/config tests pass under ASan + UBSan with leak
  detection; Ruff and strict mypy pass; all five affected production
  translation units compile as C++17 with the MinGW-w64 POSIX-thread
  toolchain; generated-schema drift, diff, placeholder, and changed-core
  terminal-dependency scans are clean. The isolated sanitizer and cross-
  compiler temporary directories were removed after verification.

### M5b-2 — TreeView (COMPLETE, AVUI-WID-022/028…031; 1042 C++ / 174 Python tests green; M5 ACTIVE)

- Added the backend-neutral `TreeView` built-in over `TreeModel`. Its
  flattened visible-node projection is iterative and stable-keyed; cursor,
  scroll anchor, multi-selection, and expanded state survive model changes by
  key and prune removed keys. Up/Down/Page/Home/End plus platform-conventional
  Left/Right parent/child behavior, Enter expansion, Space selection, wheel
  scrolling, and pointer selection all converge through semantic `tree.*`
  commands. Clicking a disclosure glyph toggles without moving the cursor.
- Expand/collapse/selection and branch-failure events use the registered
  `tree.node_expanded`, `tree.node_collapsed`, `tree.selection_changed`, and
  `tree.branch_error` taxonomy. Expansion and selection have explicit
  persistence-field declarations. Inspection exposes the `tree`/`treeitem`
  accessibility hierarchy with level, expanded, sibling position/set size,
  selection, cursor, and branch-state descriptions.
- Lazy loading is an explicit application seam rather than a serialized
  callable: with `lazy: true`, a node value carrying the bounded data hint
  `has_children: true` enters branch-local Loading on first expansion and
  emits `tree.node_expanded` with `loading: true`; the application then calls
  `complete_branch_load(key, children, error)` or
  `fail_branch_load(key, message)`. Completion accepts only a currently
  loading branch and appends all children atomically; failure marks only that
  branch with the Table 6.4 error marker and retry affordance. Right/expand on
  an errored expanded branch starts a new request. Empty completion resolves
  the hint to a leaf and removes meaningless expansion state. This concrete
  hook shape is the local interpretation of the otherwise transport-agnostic
  AVUI-WID-022 contract.
- `TreeModel` now uses stable `std::list` storage plus a JSON-key index instead
  of linear scans, performs subtree checks iteratively, enforces a 1,000,000-
  node P-7 bound, and exposes atomic `add_children` with whole-batch
  validation and one notification. This keeps visible projection practical
  and avoids recursive stack failure on deep trees.
- Painting is O(viewport rows): the full semantic projection is separate from
  the five-row render/accessibility window used in the 100,001-visible-node
  test. ASCII/light/heavy/double/rounded/dashed connector selection is
  capability-gated through the theme glyph sets, with conservative ASCII when
  no capability profile or requested set is available. Indentation is bounded
  to 1…16 cells; labels and branch messages pass through bounded sanitization.
- The built-in registry now has 16 typed factories and matching C++/Python
  schema documents. `nodes`, `node_key`, `lazy`, `indent`, and `connectors`
  have live construction adapters; referenced models must be `TreeModel` and
  declared keys must match. An owned empty tree is available when only
  `node_key` is declared. Per Table 8.6, `tree-view` is admitted by
  `dashboard`, `agent-repl`, and `trusted`, while `core`, `restricted`, and
  `embedded-minimal` remain unchanged.
- Final verification is warning-clean: 1042/1042 C++ and 174/174 Python tests
  pass; 15 focused tree/model/registry/config tests pass under ASan + UBSan
  with leak detection; Ruff and strict mypy pass; all seven affected
  production translation units compile as C++17 with the MinGW-w64 POSIX-
  thread toolchain; generated-schema drift, diff, placeholder, and changed-
  core terminal-dependency scans are clean. The isolated sanitizer and cross-
  compiler temporary directories were removed after verification.

### M5b-3 — Select/Menu/CommandPalette (COMPLETE, AVUI-WID-024/036; 1050 C++ / 175 Python tests green; M5 ACTIVE)

- Added backend-neutral `Select`, `Menu`, and `CommandPalette` built-ins over
  `KeyedListModel`. Stable scalar keys own cursor/selection identity; Select
  and palette use bounded incremental case-insensitive filtering, while Menu
  has bounded prefix typeahead with scheduler reset. Keyboard, text, hover,
  press, and semantic `select.open`/`menu.invoke`/`palette.open` command paths
  converge on the same state transitions. Selection/invocation emits the
  registered `select.chosen`, `menu.invoked`, or `palette.invoked` event with
  key, command, previous selection, and command correlation metadata.
- Choice popups are real owner-bound overlay roots rather than ad-hoc paint.
  They push modal focus scopes rooted at the popup panel, restore the invoker
  before outside-dismiss notification, and defer structural mount/removal
  across Router dispatch boundaries. `WidgetTree` now tracks overlay owners so
  an invoker unmount closes dependents first. A saturated internal close queue
  hides the popup immediately, diagnoses the rejection, and self-heals on the
  next open or owner teardown; that controlled-failure path is regression-
  tested. Tree-liveness guards suppress deferred mutations after teardown.
- Menu separators and optional AVUI-WID-036 submenus are fully implemented.
  Declarative `separators` is a unique stable-key array; `submenus` is a flat
  array of `{parent, items}` records using the root model's declared key.
  Construction is atomic, requires globally unique/reachable keys, and caps
  nested content at 4,096 items and depth 8. Right/hover opens a submenu;
  Left/Escape closes one level; an indicator and side-by-side columns make the
  active path visible without introducing a second overlay/focus mechanism.
- Per-item explicit disablement and registered command enablement are combined
  at display and activation time. `CommandRegistry::is_enabled()` evaluates
  AVUI-CMD-002 predicates with the original invoker view/scope/trace context
  without executing handlers; disabled rows remain visible with their reason,
  keyboard traversal skips them, and pointer hover cannot invoke them. Chosen
  commands then use that same invoker context and keep the popup open on a
  disabled, unknown, cancelled, or failed result with a bounded diagnostic.
- Painting and inspection stay bounded: at most 12 popup rows per column are
  painted, width sampling is capped at 1,000 items, text is sanitized, and
  accessibility exposes combobox/menu/dialog roles, expanded state, popup
  role/outside policy, visible item position, separators, disablement reasons,
  match state, and submenu depth. Choice surfaces deliberately declare no
  persistence fields. File-09 global palette providers, recent-action storage,
  and argument collection remain outside this local widget contract.
- The typed built-in registry now has 19 factories with matching C++/Python
  widget schemas, focusability, command/event catalogs, live runtime adapters,
  whole-model injection checks, and generated profile artifacts. `select`,
  `menu`, and `command-palette` are admitted by `agent-repl` and `trusted` and
  remain denied by the baseline/restricted profiles. Menu structure is live
  constructed only after atomic schema validation; choice `items` references
  must resolve to `KeyedListModel`.
- Final verification is warning-clean: 1050/1050 C++ and 175/175 Python tests
  pass; the choice/form interaction set passes 50 consecutive repetitions;
  11 focused choice/focus/registry/config tests pass five consecutive times
  under ASan + UBSan with leak detection; Ruff and strict package mypy pass;
  all eight affected production translation units compile as C++17 with the
  MinGW-w64 POSIX-thread toolchain; generated-schema drift, diff, placeholder,
  and changed-core terminal-dependency scans are clean. The isolated sanitizer
  and cross-compiler temporary directories were removed after verification.

### M5b-4 — Dialog and concrete Button confirmation (COMPLETE, AVUI-WID-014/025; 1022 C++ / 177 Python tests green; M5 ACTIVE)

- Added the backend-neutral `Dialog` built-in as a hidden mounted owner of a
  real overlay root. It supports bounded sanitized title/text content or one
  widget-body subtree, an ordered 32-action maximum, ordinary/default/cancel
  roles, default/primary/danger variants, command arguments, modal/modeless
  operation, and reject/dismiss outside-press policy. Action configuration is
  atomic, permits at most one default and cancel action, and rejects recursive
  dialog command references.
- Opening, keyboard Enter/Escape, Tab/Shift-Tab wrap, pointer actions, outside
  presses, and semantic `dialog.accept`/`cancel`/`dismiss` commands converge on
  the shared command, Router, overlay, and FocusManager machinery. Commands
  that are unknown, disabled, cancelled, or failed leave the dialog open with
  a bounded diagnostic. `dialog.opened` and `dialog.closed` are registered
  events with action-role, command, correlation, and close-reason metadata.
- Modal dimming, focus trapping, focus restoration, and dependent-overlay
  teardown are owner-bound. Modeless dialogs use the same scoped surface
  without dimming. Resize always re-centers and re-clamps the panel; constrained
  layouts keep the action row visible and scroll/clip only the body. Widget
  bodies reparent into the clipped overlay viewport while open and return to
  the owner on close without lifecycle re-entry. Queue saturation hides the
  surface immediately, diagnoses the rejected deferred removal, and recovers
  on the next open or owner teardown.
- Accessibility/inspection projects the dialog name, modal/inert semantics,
  body/action geometry, outside policy, action role/variant/enablement, and
  scroll state without declaring persistence. Destroy-safe callback guards
  prevent a close observer that tears down its owner from producing a later
  owner dereference.
- Added `DialogConfirmationService` as the concrete default implementation of
  Button's existing confirmation boundary. It presents a bounded FIFO of modal
  Dialog confirmations, resolves cancel/default actions through the same path,
  allows only one pending request per owner, and cancels safely on Button or
  tree teardown. `DeclarativeRuntimeHost` installs and owns this service unless
  an embedding explicitly injects a different one, preserving that extension
  seam while making declarative `confirm` functional by default.
- The FocusManager now watches scope roots and declared defaults as well as the
  focused node. Modal restoration relocates when any remembered target was
  destroyed, and suspended stacks clear destroyed focused/default/root pointers
  before they can be dereferenced; focused regressions cover both child-target
  and whole-root destruction during suspension (AVUI-FOC-004/005).
- The typed built-in registry now has 20 factories. Dialog schema, nested-body
  construction, action command-reference validation, runtime body attachment,
  focusability, command/event catalogs, and generated profile artifacts have
  C++/Python parity. `dialog` is admitted by `agent-repl` and `trusted`; the
  baseline, restricted, dashboard, and embedded-minimal profiles remain
  unchanged.
- Final verification is warning-clean: 1022/1022 C++ and 177/177 Python tests
  pass, including all 1066 individual CTest registrations; Ruff and strict
  package mypy pass; 17 focused Dialog/focus/config tests pass five consecutive
  ASan + UBSan runs with leak detection; all nine affected production
  translation units compile as C++17 with the MinGW-w64 POSIX-thread toolchain;
  generated-schema drift, diff, placeholder, and changed-core terminal-
  dependency scans are clean. The isolated sanitizer and cross-compiler
  temporary artifacts were removed after verification.
- Next: audit and implement the smallest complete remaining first-release
  widget slice. StatusBar/NotificationCenter (AVUI-WID-027) is the leading
  candidate because it can reuse the overlay, scheduler, presentation-state,
  and Dialog foundations; keep Canvas/custom-widget error-boundary,
  persistence, and conformance claims gated where files 13/14 are still
  absent rather than inventing those contracts.

### M5b-5 — StatusBar and NotificationCenter (COMPLETE, AVUI-WID-007/027; 1028 C++ / 178 Python tests green; M5 ACTIVE)

- Added the backend-neutral `StatusBar` built-in as a nonfocusable one-row
  surface. Its `fields` property atomically normalizes at most 32 unique,
  ordered field definitions with bounded sanitized text/detail, left/center/
  right alignment, auto/flex/fixed width policy, and all eight shared
  presentation states. Width allocation stays within the offered cells;
  state-specific monochrome markers, style parts, inspection, and status-role
  accessibility expose degraded/error/loading/freshness conditions without
  relying on color.
- `status.refresh` is a widget-local semantic command. It walks the existing
  BindingEngine reverse dependency graph, deduplicates every provider bound to
  that StatusBar, and requests refresh through ProviderManager so provider
  lifecycle and overlap policy remain authoritative. The result reports each
  provider plus accepted/skipped/failed totals; no parallel refresh path was
  introduced.
- Added `NotificationCenter` as a hidden, zero-measure, nonfocusable owner of
  a real dependent overlay. The overlay uses `ChildrenOnly` pointer policy, so
  only the visible notification cards intercept pointer releases and the rest
  of the overlay passes through to the underlying view. Posts never resize the
  base layout or move focus. Cards are nonfocusable, use explicit non-color
  severity glyphs, expose polite `status` semantics by default, and use
  `alert`/assertive semantics only when the post explicitly opts in.
- Notification policy is bounded and observable: `max_visible` defaults to 3
  and is closed to 1…32; additional live posts become a counted `+n more`
  aggregate instead of an unbounded queue; history retains at most 128 records
  with eviction accounting; messages are sanitized and bounded to 4096 bytes;
  monotonic duration defaults to 5 seconds and is closed to 0…3600 (zero means
  persistent). Position, complete severity-style mapping, duration,
  max-visible, and muted severities declare state-version-1 persistence fields
  while actual snapshots remain gated on missing file 13.
- `notification.posted`, `notification.expired`, and
  `notification.acknowledged` are registered typed events. Semantic commands
  implement targeted/latest dismiss, dismiss-all, and explicit history open.
  Muted posts remain bounded history records but never mount a card. Posts
  marked `requires_decision` are rejected with a diagnostic directing the
  caller to Dialog, enforcing AVUI-WID-027's decision-critical boundary.
  Explicit `notifications.open_history` owns a modal Dialog containing the
  bounded recent list; this is the sole notification path allowed to establish
  a focus scope, and closing it restores the original target.
- Structural overlay mutations are deferred through the runtime queue and
  coalesced; stale cards are hidden immediately before teardown. Timer,
  command, Router, Dialog, and overlay lifetimes use destroy-safe guards,
  cancel on unmount, and remain owner-bound through recursive overlay cleanup.
  Queue rejection rolls a new visible/overflow post back and records a bounded
  diagnostic instead of claiming delivery.
- The typed built-in registry now has 22 factories. Strict registered schemas,
  live construction, command/event catalogs, and generated profile artifacts
  have C++/Python parity. `status-bar` and `notification-center` are admitted
  by `dashboard`, `agent-repl`, and `trusted`, but remain denied by `core`,
  `restricted`, and `embedded-minimal`.
- Final verification is warning-clean: 1028/1028 C++ and 178/178 Python tests
  pass, including all 1072 individual CTest registrations; Ruff and strict
  package mypy pass; eight affected status/notification/config/registry/event
  tests pass five consecutive ASan + UBSan runs with leak detection; all five
  changed production translation units compile as C++17 with the MinGW-w64
  POSIX-thread toolchain; generated-schema drift, diff, placeholder, and
  changed-core terminal-dependency scans are clean. The isolated sanitizer and
  cross-compiler temporary directories were removed after verification.
- Next: audit and implement the smallest complete locally specified portion of
  the Canvas/custom-widget substrate. Keep the error-boundary, persistence,
  control-plane, telemetry, and conformance claims gated where files 10 and
  13–16 are absent rather than inventing their contracts.

### M5b-6 — Canvas, registered renderers, and strict Painter audit (COMPLETE, AVUI-REN-004, AVUI-WID-026/032/034/035; 1042 C++ / 179 Python tests green; M5 ACTIVE)

- Completed the bounded Painter contract that Canvas/custom widgets depend on.
  `PainterMode::Strict` now raises typed `PaintError` on the first malformed or
  out-of-clip `put`, text cluster, or fill cell; production retains clip-and-
  count behavior, now including the clipped portion of bulk fills. Nested
  painters inherit audit mode, drop counters fold with saturating arithmetic,
  and `local_painter()` provides a clipped surface whose `{0,0}` is the
  surface origin. All coordinate arithmetic that can cross int32 boundaries
  uses 64-bit intermediates, and extreme-coordinate tests cover constructor,
  sub-painter, text, fill, and clear paths without undefined behavior.
- `PipelineConfig::strict_paint` applies the audit uniformly to base,
  overlay, and too-small fallback layers. `RuntimeHostConfig::strict_paint`
  exposes the same development/conformance switch through the declarative
  host. Production frame metrics continue to report every dropped painter
  write without changing commit behavior (AVUI-REN-004).
- Added the backend-neutral `CanvasWidget` and `CanvasRendererRegistry`.
  Registered renderer declarations use stable bounded names, a required paint
  callback, optional pure measure callback, ordered unique style parts,
  semantic role/name/value metadata, origin, and explicit override. Duplicate
  diagnostics identify both origins and leave the original intact unless the
  incoming declaration explicitly requests replacement. Registration metadata
  is bounded and the same validation is applied to the in-code callback path.
- Renderer callbacks receive only a local bounded `Painter` and immutable
  `CanvasRenderContext` (size, resolved base style, and declared resolved part
  styles), never a backend or raw Canvas. Named renderer resolution happens at
  mount through the tree's injected non-owning registry; unknown names never
  import code, enter a visible error presentation state, and emit a bounded
  diagnostic. Focus remains opt-in. Inspection reports renderer source/name/
  origin, measure support, presentation, declared style parts, and
  accessibility metadata without invalidating or mutating the widget.
- In-code paint/measure callbacks are runtime-only members: they are not
  reactive properties, configuration values, persistence fields, or JSON.
  The only Canvas property is the registered renderer name. Declarative
  schemas require that nonempty stable name and reject callable-shaped text;
  the `canvas` built-in is the 23rd factory and is admitted by `dashboard`,
  `agent-repl`, and `trusted` while remaining denied by `core`, `restricted`,
  and `embedded-minimal`. C++ construction, C++/Python schemas and catalogs,
  and both generated profile artifacts are in parity.
- Paint exceptions other than strict bounds faults deliberately propagate to
  the future nearest error boundary; file 14 owns containment and recovery,
  so Canvas does not invent a competing local boundary. Snapshot migration
  and custom-widget persistence remain gated on absent file 13; worker
  qualified-name/closure policy depends on the absent per-language API of
  file 11; the formal cross-language custom-widget conformance harness remains
  gated on absent file 15. Existing `WidgetRegistry` continues to provide the
  locally implementable custom-type factory/schema/state-version/capability/
  origin metadata and both-origin override diagnostics.
- Final verification is warning-clean: 1042/1042 C++ and 179/179 Python tests
  pass, including all 1086 individual CTest registrations; Ruff and strict
  package mypy pass; 23 affected Canvas/Painter/config/registry tests pass five
  consecutive ASan + UBSan runs with leak detection; all six changed
  production translation units compile warning-free as C++17 with the
  MinGW-w64 POSIX-thread toolchain; generated-schema drift, diff, placeholder,
  and changed-core terminal-dependency scans find no new violations. The
  isolated sanitizer and cross-compiler temporary directories were removed
  after verification.
- Follow-up: M5b-7 closes the remaining executable registration/declarative
  seam. Capability selection and the explicit file 11/13–15 surfaces remain
  gated as recorded below.

### M5b-7 — executable custom-widget declarative registration (COMPLETE, AVUI-WID-032/035; 1044 C++ / 181 Python tests green; M5 ACTIVE)

- `WidgetRegistry::add` now enforces the complete locally specified
  registration envelope before mutation: stable bounded external and type
  spellings, a bounded config-schema ID, a bounded nonempty origin, factory,
  valid slots, and a bounded capability map. Primary capability values are
  exactly `required` or `preferred`; a `<name>_fallback` must pair with the
  matching preferred capability and name a stable degraded renderer. Empty
  capability declarations remain valid. The 256-byte metadata and 64-entry
  capability ceilings are the local bounded-everything interpretation of P-7.
- Registration now carries inert declarative tree metadata for child-container,
  focusable, and named-slot behavior. Every built-in registration publishes
  the same metadata as the generated core catalog, so an exact registry
  snapshot does not depend on constructing a widget to validate composition or
  focus.
- Added `config::declarative_catalog(const WidgetRegistry&)`. It snapshots the
  exact supplied registry, including registered schema documents, while
  retaining the core provider/model/parser/transform/command metadata; it
  never invokes a factory. Custom names from this explicit snapshot are usable
  under the selected declarative profile because generated profile artifacts
  cannot enumerate embedding-owned types. Ad-hoc catalog edits are still
  profile-gated, preserving the closed validation corpus and preventing an
  ordinary metadata insertion from silently becoming trusted.
- The same catalog seam is public in Python over typed `WidgetRegistration`
  metadata. C++ and Python tests prove that a registered `sparkline` custom
  type receives the shared schema range diagnostic, materializes schema
  defaults, participates in focus planning, excludes absent built-ins from an
  exact registry, and stays inert until C++ live forest construction invokes
  its config-aware factory.
- A null schema document remains intentionally valid only for an in-code-only
  registration; stage 10 continues to reject any such type used declaratively.
  Runtime evaluation of required/preferred terminal capabilities remains open:
  file 05 supplies no canonical capability-name-to-profile-field mapping or
  fallback-renderer dispatch API, so this slice validates declarations without
  inventing those semantics. Snapshot migration (file 13), error boundaries
  (file 14), worker qualified-name policy (file 11), and the formal custom
  conformance harness (file 15) retain their existing gates.
- Final verification is warning-clean: 1044/1044 C++ and 181/181 Python tests
  pass, including all 1088 individual CTest registrations; Ruff and strict
  package mypy pass; seven affected registry/config/conformance tests pass five
  consecutive ASan + UBSan runs with leak detection; all three changed
  production translation units compile warning-free as C++17 under the
  MinGW-w64 POSIX-thread toolchain; generated-schema drift, diff, placeholder,
  and changed-core terminal-dependency scans are clean. The isolated sanitizer
  and cross-compiler temporary directories were removed after verification.
- Next: audit the remaining ungated M4/M5 surface and take the smallest complete
  first-release slice. Do not implement capability selection until a canonical
  mapping/dispatch contract exists.

### M5c-1 — Flex and Grid containers (COMPLETE, AVUI-LAY-011; 1057 C++ / 183 Python tests green; M5 ACTIVE)

- Replaced the former `FlexLayout` and `GridLayout` declarations with complete
  integer-only policies. Flex uses intrinsic main-axis bases,
  per-child grow/shrink weights, deterministic declaration-order residue,
  start/center/end/space-between justification, container and per-child cross
  alignment, exact final remeasurement, and collapsed-child omission. A zero
  shrink weight means "shrink after weighted peers," not an unsatisfiable
  hidden minimum; over-constrained layouts therefore remain bounded and
  sum-exact. Weight values are bounded to 0…10000.
- Grid resolves the existing six length units independently on each axis,
  supports explicit cells and spans, creates referenced undeclared tracks as
  `auto`, and assigns omitted placements row-major over the declared column
  count (or one implicit auto column). Non-spanning intrinsic contributions
  establish auto-track bases first; unmet spanning residue then advances
  cell-by-cell in track declaration order. Track and coordinate arithmetic is
  saturating, and each axis is bounded to 4096 tracks with positive bounded
  spans.
- Added real `widgets::Flex` and `widgets::Grid` containers. They delegate to
  the policies, clip children to their content rectangle, expose validated
  invalidating setters, preserve collapsed-child behavior, and emit
  `arranged_by=flex|grid` inspection records. The built-in registry now has 25
  factories; both types are child containers in the C++ registry, core
  declarative catalog, Python registry, and every generated profile.
- C++ and Python config schemas publish the full writable property surface and
  nested defaults. The live runtime builds both widgets from validated plans;
  every schema-declared writable field has a binding adapter with last-good
  preservation. Construction validates per-child `items` and `placements`
  cardinality, and the shared profile artifacts were regenerated without
  drift.
- Tests cover weighted growth/shrink, all alignments, collapsed children,
  monotone/sum-exact flex allocation, explicit and implicit grid tracks,
  deterministic spanning residue, invalid bounds, widgets, registry,
  schemas/defaults, bindings, declarative construction, and the complete
  headless render pipeline. `m5_flex_grid_containers.jsonl` pins the real
  Grid→Flex display list.
- The adjacent config-package/lockfile surface was audited first and remains
  deliberately gated: the published specs do not define the manifest filename
  and shape, import parameter/slot binding wire format, or lockfile schema.
  Inventing any of those would create an incompatible public contract.
- Final verification is warning-clean: 1057/1057 core C++ GoogleTests and all
  1101 CTest registrations pass, as do 183/183 Python tests, Ruff, strict
  package mypy, generated-schema drift, and diff checks. The 16 affected
  layout/widget/config/registry/golden tests pass five consecutive ASan +
  UBSan runs; all eight changed production translation units compile as
  warning-free C++17 under the MinGW-w64 POSIX-thread toolchain. Targeted
  staged-stub/TODO and changed-core terminal-dependency scans find no
  unfinished Flex/Grid paths or forbidden dependencies.
- Next: implement the remaining explicitly described AVUI-LAY-011 container
  surface (tabs/view-stack and split-pane) in complete slices.
  Keep config packages gated until their missing wire formats are normative.

### M5c-2 — Frame container (COMPLETE, AVUI-LAY-011; 1064 C++ / 183 Python tests green; M5 ACTIVE)

- Added `layout::FrameLayout`: the owning widget's box model determines the
  child constraint and final content rectangle, collapsed children receive
  the shared zero arrange, inspection records `arranged_by=frame`, and a
  second content child is rejected rather than silently stacked. A temporarily
  empty imperative frame remains valid during tree assembly; the declarative
  schema requires exactly one `children` item and permits no slots.
- Added the real registered `widgets::Frame` (`frame`) with a one-cell default
  border, uniform bounded padding, reactive config-eligible `title`, `footer`,
  and `padding` properties, clipped child painting, and `border`/`title`/
  `footer` style parts. It uses the active theme glyph set (ASCII only for an
  unwired fallback), grapheme-safe caption ellipsis, border-aware intrinsic
  width, and preserves the specified border-only or middle-dot presentation
  when the box model collapses.
- `Frame` is the sole type, rather than an invented `Panel` alias: Table 5.6
  names the surface “Frame / panel,” while the legacy mapping explicitly pins
  `Frame.title`. Border glyph choice remains theme-owned; no unsupported
  border-style configuration vocabulary was introduced.
- C++ and Python schemas/catalogs, the live factory/runtime, binding metadata,
  all six generated profiles, construction defaults, and validation are in
  parity. The built-in catalog now has 26 types. Declarative Frame properties
  use the ordinary reactive property assignment/binding path, including
  last-good preservation after an invalid live padding update.
- Enforcing Frame's exact child cardinality exposed a generic C++ schema
  parity gap. The fragment validator now honors `minItems`/`maxItems`,
  `minProperties`/`maxProperties`, and `minLength`/`maxLength`; string lengths
  count Unicode scalar values, matching JSON Schema and Python `jsonschema`
  rather than counting UTF-8 bytes. A focused cross-shape regression test pins
  both lower and upper bounds.
- Layout, widget, schema/default, binding, construction, registry, and runtime
  tests cover the complete path. `m5_frame_container.jsonl` pins a themed
  Unicode Frame and content child after traversal through WidgetTree,
  LayoutEngine, StyleEngine, FramePipeline, and the headless backend.
- Final verification is warning-clean: 1064/1064 core C++ GoogleTests and all
  1108 CTest registrations pass, as do 183/183 Python tests, repository-wide
  Ruff, strict package mypy, generated-schema drift, and diff checks. The 12
  affected Frame/layout/config/registry/golden tests pass five consecutive
  ASan + UBSan runs with leak detection; all six changed production
  translation units compile warning-free as C++17 under the MinGW-w64
  POSIX-thread toolchain. Placeholder and changed-core terminal-dependency
  scans are clean. The unrelated extraneous `f` prefix discovered by the
  repository-wide Ruff pass was removed from `gen_unicode_tables.py` without
  changing generated output.
- Next: implement split-pane as the remaining normative AVUI-LAY-011
  container slice. Keep config packages gated until their
  manifest, slot-binding, and lockfile wire formats are published.

### M5c-3 — Tabs / ViewStack container (COMPLETE, AVUI-LAY-011; 1071 C++ / 184 Python tests green; M5 ACTIVE)

- Added `layout::ViewStackLayout`: the selected page alone is measured under
  the owning box model and receives the full content rectangle; every
  inactive page is zero-arranged and recorded as `view-stack-inactive`, while
  the selected record is `view-stack`. Empty imperative instances are valid
  during assembly, and an out-of-range selection is a typed layout error.
- Added the real `widgets::Tabs` and canonical built-in spelling `tabs`. Table
  5.6 specifies “Tabs / view stack” as one arrangement family, and the domain
  glossary uses `tabs`; the published files provide no separate ViewStack
  behavior, tab-label model, or tab-strip rendering/config contract. Therefore
  no incompatible alias or invented chrome vocabulary was added. The complete
  specified surface is the view-stack behavior plus a bounded zero-based,
  reactive, config-eligible `active_index` and wrapping imperative next/
  previous activation helpers.
- Inactive pages remain mounted so their scroll offsets, selection/filter
  state, and other widget-local state survive switching. They are projected
  to `HIDDEN` and zero geometry, excluding them from painting, traversal,
  cursor ownership, and pointer hit testing. Focus history is keyed by stable
  page ID; switching reveals the target first, restores its remembered
  eligible descendant (or its first eligible target), then hides the prior
  page, avoiding focus requests into a hidden subtree.
- `Widget::add_child` now has a no-throw, ownership-preserving
  `on_children_changed` notification. Tabs uses it during pre-mount assembly
  to project page visibility before lifecycle hooks and ordinary layout, so
  measurement remains idempotent rather than being the normal source of a
  visibility mutation. A defensive synchronization remains for supported
  frame-boundary structural additions.
- C++ and Python schemas/catalogs, runtime construction, binding metadata,
  post-build cross-field validation, and all six generated profiles are in
  parity. Declarative tabs require 1…4096 children, permit no named slots, and
  require `active_index` to select an actual child; live bindings preserve the
  last good page after an invalid dynamic index. The built-in catalog now has
  27 types.
- Tests cover selected-only measurement/arrangement, invalid selection,
  selected-only paint, visibility, zero geometry, focus restoration,
  traversal and pointer exclusion, mounted scroll/selection retention,
  schema defaults/ranges/cross-field validation, live binding failure,
  runtime construction, registry/profile parity, and the full render path.
  `m5_tabs_view_stack.jsonl` pins the atomic display-list transition from the
  second page to the first without inactive-page content leaking into either
  frame.
- Final verification is warning-clean: 1071/1071 core C++ GoogleTests and all
  1115 CTest registrations pass, as do 184/184 Python tests, repository-wide
  Ruff, strict package mypy, generated-schema drift, profile presence, and
  diff checks. The 13 affected layout/widget/focus/config/registry/golden
  tests pass five consecutive ASan + UBSan runs with leak detection; all
  seven changed production translation units compile warning-free as C++17
  under the MinGW-w64 POSIX-thread toolchain. Placeholder and changed-core
  terminal-dependency scans are clean.
- Next: implement split-pane as the last staged Table 5.6 container. Keep
  config packages gated until their manifest, slot-binding, and lockfile wire
  formats are normative.

### M5c-4 — SplitPane container (COMPLETE, AVUI-LAY-011; 1080 C++ / 185 Python tests green; M5 ACTIVE)

- Added `layout::SplitPaneLayout` with horizontal/vertical axes, per-absolute-
  child positive weights, one-cell default minima, collapsed-child exclusion,
  and one-cell dividers between visible neighbors. Missing weights/minima
  default to 1; explicit entries are bounded to 1…1,000,000 and vectors to
  4096 items. Exact second-pass constraints feed each child and every arranged
  region records `arranged_by=split` for layout inspection.
- Allocation is integer-only and deterministic. Weighted shares fill the
  main-axis track space exactly whenever declared minima fit; regions whose
  share falls below their minimum are fixed first and the residue is
  redistributed among the remaining regions. When minima cannot fit, they
  remain hard bounds and the ordinary clipped too-small path contains the
  overflow instead of silently violating the declaration.
- Added the real registered `widgets::SplitPane` under the canonical external
  spelling `split` (the domain glossary's container name), rather than
  inventing a second `split-pane` alias. It paints theme-selected vertical or
  horizontal divider glyphs through the `divider` style part and clips child
  painting to its content rectangle.
- Pointer presses on divider cells use the existing Router capture contract;
  moves remain routed to SplitPane outside its frame until release/cancel.
  Drags clamp the two neighboring regions to their declared minima and rebase
  every visible weight from the exact current integer extents before changing
  the pair. A same-size subsequent frame therefore reproduces the drag exactly
  while non-neighbor regions remain unchanged. Live weights are also exposed
  in inspection and declared as a snapshot persistence field without
  inventing the missing file-13 snapshot wire format.
- C++/Python schemas, typed catalogs, generated profiles, runtime construction,
  write-only live binding adapters, and post-build per-child vector validation
  are in parity. Declarative Split requires 2…4096 `children`, permits no named
  slots, and exposes `axis`, `weights`, and `minima`; the built-in catalog now
  has 28 types. Binding faults retain the last good arrays.
- Tests cover weighted and minimum-constrained allocation, both axes,
  inspection records, exact drag persistence, pointer capture beyond the
  physical frame, bounds and child cardinality, painting/inspection/
  persistence metadata, registry/profile/schema/default/runtime/binding
  parity, and the full headless render path. `m5_split_pane.jsonl` pins the
  divider and right-region movement across two committed frames.
- Final verification is warning-clean: 1080/1080 core C++ GoogleTests and all
  1124 CTest registrations pass, as do 185/185 Python tests, repository-wide
  Ruff, strict package mypy, generated-schema drift, and diff checks. The 13
  affected layout/widget/config/registry/golden tests pass five consecutive
  ASan + UBSan runs with leak detection; all eight changed production
  translation units compile warning-free as C++17 under the MinGW-w64
  POSIX-thread toolchain. The generated profile copies are synchronized.
- Next: re-audit the remaining ungated M4/M5 surface and take the smallest
  fully specified slice. Keep config packages gated until their manifest,
  slot-binding, and lockfile wire formats are normative.

### M4k-1 — AVUI/Python render data plane + headless Backend (COMPLETE, 1080 C++ / 202 Python tests green; M4 ACTIVE)

- Added the first native Python core packages under `avui.core`, `avui.render`,
  `avui.runtime`, and `avui.backend`. Geometry uses named signed-32-bit
  `Point{x,y}`, non-negative `Size{width,height}`, and half-open `Rect`; the
  core/render packages have no terminal imports or I/O (AVUI-DOM-003,
  AVUI-BCK-005).
- Added frozen typed Color/Attr/Style and Cell records, a Canvas with explicit
  coverage tracking and atomic wide-grapheme overwrite/clear semantics, and
  canonical `avui.display/v1` Run/Clear/Cursor serialization and validation.
  Python parses and reserializes all 31 committed C++ golden frames exactly,
  byte for byte, including styled Unicode, cursor, title, overlay, resize, and
  staged-container artifacts (AVUI-REN-002/003).
- Added the bounded 16-rectangle DamageSet with the exact 1.25 merge and 60%
  promotion rules plus absolute-position diff transactions. Diffs merge gaps
  of at most four cells, extend old/new wide footprints, split only on style
  boundaries outside continuations, and satisfy apply(diff(old,new)) == new;
  a seeded 200-pair mixed narrow/wide/style corpus pins the property
  (AVUI-REN-010/011).
- Added the immutable, canonical `avui.caps/v1` profile shape and typed Backend
  ABC/error/input-mode contract. `HeadlessBackend` implements idempotent
  lifecycle, strict begin/write/clear/cursor/title/commit transactions,
  scripted normalized events, shutdown intent and resize, effective input-mode
  negotiation, cell-matrix/plain-text/styled-run/canonical-snapshot inspection,
  bounded oldest-first frame-history eviction, and recoverable/fatal commit
  injection without advancing the committed canvas (AVUI-BCK-004/006/008/013,
  AVUI-REN-012).
- Added `VirtualClock` as the explicit fake-time source used with headless
  scripted events; the backend never sleeps or advances time implicitly.
  Focused tests cover geometry, wide footprints, normative damage examples,
  diff equivalence, schema rejection/round trips, every C++ golden artifact,
  backend lifecycle/transactions, cursor/title and trailing-space policies,
  scripted events/resize/shutdown, fake time, mode negotiation, bounded
  recording, and recoverable/fatal failure behavior.
- Final verification: 1080/1080 core C++ GoogleTests, all 1124 CTest
  registrations, and 202/202 Python tests pass. Repository-wide Ruff, strict
  package mypy, generated-schema drift, and `git diff --check` are clean.
- Next: add Python UAX #29/#11 text segmentation/width/sanitization and the
  bounded Painter surface, then build the Python frame pipeline/runtime above
  these primitives before adding the Python-first POSIX curses Backend. Keep
  direct Python VT/Windows staged behind AVUI-BCK-014.

### M4k-2 — AVUI/Python Unicode text engine + bounded Painter (COMPLETE, 1080 C++ / 216 Python tests green; M4 ACTIVE)

- Added `avui.text` with Unicode 15.1 extended grapheme segmentation, display
  width, strict UTF-8 decode/validation, incremental decoding, hostile-text
  sanitization, designated-view SGR styling, and explicit byte/code-point/
  grapheme/cell position-domain conversions. Python-only surrogate values are
  consistently normalized to U+FFFD at every public text boundary
  (AVUI-TXT-001…003/006).
- The runtime UCD is exactly pinned to `unicodedataplus==15.1.0`, matching the
  C++ generated tables rather than inheriting the host Python release's
  Unicode version. Import is verified at runtime; the extension's expected
  free-threaded-CPython GIL fallback warning is suppressed narrowly while all
  other runtime warnings remain visible (D-22, AVUI-TXT-001).
- Grapheme segmentation implements the full UAX #29 extended-cluster state
  machine used by C++, including CR/LF and controls, Hangul syllables,
  Prepend/SpacingMark/Extend, Indic conjunct linker state, extended-
  pictographic ZWJ sequences, and regional-indicator pairing. The Python test
  suite runs all 1,187 cases in the shared Unicode 15.1
  `GraphemeBreakTest.txt` corpus.
- Width uses the same category, East Asian Width, Extended_Pictographic, and
  Emoji_Presentation properties and the same UTF-8/ascii-only, ambiguous-
  width, emoji-width, VS15, and VS16 policy rules as C++. Sanitization expands
  tabs by display cells, preserves line boundaries, replaces or caret-renders
  controls, uses maximal-subpart UTF-8 replacement, and strips complete or
  unterminated CSI/OSC/DCS/SOS/PM/APC sequences. `sanitize_sgr` admits only
  bounded SGR style changes and strips all other terminal controls
  (AVUI-TXT-001/002/006).
- Added Python `Painter` as the sole bounded Canvas paint view: relative
  origins, intersected clip chains, atomic wide-footprint rejection,
  saturating dropped-write accounting, strict typed faults, fill/clear,
  same-origin sub-painters, local-coordinate painters, and grapheme-before-
  width text painting now match the C++ contract (AVUI-REN-004,
  AVUI-TXT-004/005).
- Final verification: 1080/1080 core C++ GoogleTests, all 1124 CTest
  registrations, and 216/216 Python tests pass. Repository-wide Ruff, strict
  package mypy, generated-schema drift, warning-as-error focused Unicode
  tests, and `git diff --check` are clean.
- Next: port the backend-neutral ten-stage frame pipeline and the minimum
  single-writer runtime/session substrate required to drive it against
  `HeadlessBackend`; preserve C++ ordering and failure semantics before adding
  the Python-first POSIX curses Backend. Keep direct Python VT/Windows staged
  behind AVUI-BCK-014.

### M4k-3 — AVUI/Python ten-stage frame pipeline (COMPLETE, 1080 C++ / 230 Python tests green; M4 ACTIVE)

- Added `render.FramePipeline`, the standalone `Paintable` contract,
  `PipelineConfig`, modal `OverlayOptions`, immutable per-stage timings, and
  frame metrics. The pipeline runs invalidation, resolved-style boundary,
  measure, arrange, bounded paint, overlay composition, cursor/title
  resolution, diff, exactly one Backend transaction, and metrics publication
  in the normative order (AVUI-REN-005/007/008).
- Structural mounts/unmounts queue until the next frame boundary. Base-tree
  changes promote full damage; overlay removal reuses only its last touched
  footprint, while modal overlays retain full-viewport damage. Mount order is
  deterministic z-order, untouched overlay cells remain transparent,
  explicitly painted blanks are opaque, and composition preserves atomic wide
  footprints (AVUI-REN-009/010/013).
- Resize observation rebuilds the damage domain, bumps the geometry epoch,
  drops the incompatible diff base, and forces one full frame. Optional
  minimum-size gating suspends node measure/arrange/paint and presents the
  centered `terminal too small` fallback until a full-frame recovery resize
  (AVUI-BCK-011, AVUI-LAY-007).
- Stage 7 selects the highest unobscured in-viewport overlay cursor, otherwise
  the first unobscured base cursor, and suppresses cursor output when the
  Backend lacks control or the fallback is active. The highest overlay title
  wins over the base request; unsupported titles remain a Backend-counted
  degradation (AVUI-REN-014).
- Diffing is restricted to the collected DamageSet except after full damage.
  The committed Canvas and frame observer advance only after successful
  Backend commit; a recoverable failure restores the exact frame damage for an
  immediate retry against the last successful diff base. Fatal Backend errors
  propagate to the runtime owner (AVUI-REN-011/012, AVUI-BCK-013).
- Tests cover idle zero-work, FPS/deadline boundaries, configuration, strict
  and counted Painter faults, stage ordering, damage coalescing, differential
  redraw equivalence, sequence/metrics/observer data, recoverable failure,
  resize, queued replacement/cancellation, transparency, modal dimming, wide
  overlays, footprint-limited close, capability-aware cursor/title precedence,
  and too-small recovery. The two-frame `basic_mount_and_edit` stream is
  byte-identical to the committed C++ golden.
- Final verification: 1080/1080 core C++ GoogleTests, all 1124 CTest
  registrations, and 230/230 Python tests pass. Repository-wide Ruff, strict
  package mypy, generated-schema drift, warning-as-error Python tests, and
  `git diff --check` are clean.
- Next: implement the Python bounded priority runtime queue, timer scheduler,
  Application lifecycle/ordered cleanup, and single-writer RuntimeSession that
  acquires `Backend`, commits the first frame before RUNNING, normalizes and
  coalesces input, drives `FramePipeline`, waits on computed deadlines, and
  always restores the backend. Then add the Python-first POSIX curses Backend.

### M4k-4 — AVUI/Python runtime core + async session (COMPLETE, 1080 C++ / 275 Python tests green; M4 ACTIVE)

- Added the thread-safe five-lane `RuntimeQueue` with the normative capacities,
  strict priority, per-lane batch caps, 256-message cycle budget, FIFO order,
  application-wide sequencing, latest-value coalescing, lane-specific
  backpressure/drop/collapse behavior, shutdown admission, counters, and an
  exception-contained cross-thread wake seam (AVUI-RUN-033/034/039).
- Added nested `Scope` ownership with downward-only cancellation, child-first
  teardown, reverse cleanup order, removal handles, idempotence, and cleanup-
  error aggregation. `Scheduler` uses only monotonic `Clock`, posts callbacks
  through the timer lane, skips/counts missed repeating ticks, binds timers to
  scopes, and supplies the specified debounce/throttle edge policies and 120ms
  resize default (AVUI-RUN-035…038).
- Added the eight-state `Application` FSM, typed lifecycle faults and monotonic
  notifications, the fixed 11-step startup and 9-step shutdown orderings,
  successful-first-frame guard, one shared queue/lifecycle/frame sequence
  domain, single runtime-owner claim, bounded driving helpers, immutable first
  shutdown reason, and cleanup aggregation that continues through terminal
  restoration even when a lifecycle observer or cleanup hook fails
  (AVUI-RUN-025…031/033).
- Added `RuntimeSession` as the executable Python seam. Construction remains
  terminal-inert; startup binds one UI writer, acquires the Backend and modes,
  commits the first frame before `RUNNING`, stamps/coalesces Backend events into
  lane 1, bounds event intake, converts EOF to an emergency lane-0 shutdown,
  drains scheduler/queue work, attempts at most one frame, and calculates waits
  from timer/frame deadlines. Handler, commit, startup, wait, and task-
  cancellation failures all perform ordered restoration before propagating
  (AVUI-RUN-003/004/007/029/030, AVUI-BCK-001/002/004).
- The primary host API is `await RuntimeSession.run_async()`. Queue posts wake
  it with `loop.call_soon_threadsafe`; Backend gained a same-writer nonblocking
  async-wait seam, with native Backend overrides possible. `run()` is a
  convenience around `asyncio.run` only when no event loop is active and fails
  clearly otherwise, preserving the Python 3.11 async-native contract. Backend
  event imports are annotation-only, so `avui.backend` and `avui.runtime` are
  order-independent and cycle-free.
- Added 45 focused tests covering every queue overflow/fairness policy,
  concurrent posts and wakes, scope error unwinding, timer ordering/missed
  ticks/scope suppression/debounce/throttle, lifecycle legality/order/
  sequencing/idempotence, first-frame gating, resize latest-value coalescing,
  bounded pump backpressure, host/EOF shutdown, writer-thread exclusion,
  asyncio worker wake/cancellation/active-loop refusal, and restoration after
  startup, handler, frame, and Backend-wait faults.
- Final verification: warning-free build; 1080/1080 core C++ GoogleTests; all
  1124 CTest registrations; and 275/275 Python tests with RuntimeWarnings as
  errors. Repository-wide Ruff, strict package mypy, generated-schema drift,
  import-order smoke checks, and `git diff --check` are clean.
- Next: implement the Python-first POSIX curses Backend against this runtime,
  including capability discovery, raw-mode restoration, normalized input,
  resize/EOF handling, transactional diff output, and an event-loop-native
  reader wake path. Keep direct Python VT/Windows staged behind AVUI-BCK-014.

### M4k-5 — AVUI/Python POSIX curses Backend (COMPLETE, 1080 C++ / 291 Python tests green; M4 ACTIVE)

- Added exported `CursesBackend`/`CursesConfig` over the standard-library
  ncurses binding. Construction performs no terminal I/O; explicit startup
  enforces one process curses owner, rejects `TERM=dumb` before acquisition,
  enters noecho/cbreak/keypad/nonblocking mode, applies a bounded `ESCDELAY`,
  and rolls every partial startup step back. Shutdown reverses negotiated
  paste/mouse modes, cursor, delay, window modes, tty state, signal ownership,
  and descriptors idempotently while counting cleanup faults
  (AVUI-BCK-001/002/004/010/013).
- Capability publication is immutable `avui.caps/v1`: actual dimensions,
  ncurses version, terminfo cursor/mouse evidence, `TERM` profile classification,
  `NO_COLOR`, indexed color/pair counts, supported attributes, locale Unicode,
  and conservative unavailable enhancement fields. Unknown terminals degrade;
  no curses object, constant, pair number, or window handle crosses the public
  Backend API (AVUI-BCK-005/006/007/012).
- Output is staged under the existing Backend transaction contract and applied
  with absolute cell positions, complete wide-cell validation/clipping,
  bottom-right ncurses handling, clear regions, capability-gated attributes,
  color degradation, cursor arbitration, `noutrefresh()`, and exactly one
  `doupdate()` per commit. Transactions/cells and consecutive recoverable
  failures are bounded; failed commits request a curses full refresh and
  eventually escalate as typed terminal loss without exposing control bytes
  (AVUI-BCK-004/012/013, AVUI-REN-011/012).
- Added the backend-neutral `full_damage_requested`/consume seam to `Backend`
  and `FramePipeline`. Curses' bounded `(fg,bg)` LRU pair cache reuses indexed
  pairs deterministically, marks its screen clear on eviction, and requests a
  full semantic repaint on the following frame so dependent cells cannot keep
  stale pair meanings. `NO_COLOR` bypasses pair allocation entirely
  (AVUI-BCK-012, AVUI-REN-007).
- Input is bounded and normalized to immutable AVUI events before admission:
  printable graphemes, control/named/function/shift/Alt keys, bounded bracketed
  paste with byte-count/truncation metadata, curses mouse press/release/click/
  wheel/motion with portable modifiers and motion coalescing, and readable-
  descriptor EOF as a consumable shutdown intent. Raw curses codes remain
  private (AVUI-EVT-001/004/005).
- POSIX resize ownership uses a nonblocking close-on-exec self-pipe. The
  installed SIGWINCH handler only writes a byte; UI-context code drains and
  coalesces it with `KEY_RESIZE`, waits the configured 120ms settle interval,
  re-reads the physical tty size, resizes curses, updates only capability
  dimensions, and emits one direct `view.resized`. The host signal disposition
  is restored exactly. Sync wait uses `select`; async wait uses
  `loop.add_reader` for terminal and resize descriptors (AVUI-BCK-011,
  AVUI-RUN-012/038).
- Added 16 focused tests over an injected curses/window double and a real PTY:
  inert construction/discovery, `TERM=dumb`, partial rollback/owner release,
  input modes/restoration, one-flush styled transactions, recoverable/fatal
  output faults, pair eviction/full-damage, `NO_COLOR`, normalized text/keys/
  paste/mouse/EOF, debounce, async FD wake, SIGWINCH handler restoration,
  RuntimeSession ownership, and a real ncurses commit + real 30x6→40x8 resize
  with exact pre/post termios equality.
- Final verification: 1080/1080 core C++ GoogleTests, all 1124 CTest
  registrations, and 291/291 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict package mypy, generated-schema drift, real PTY
  conformance, and `git diff --check` are clean.
- Next: audit the remaining Python realization gap now that its complete
  headless/curses runtime path exists. Prioritize the first dependency-complete
  style/layout/widget slice needed for a native Python application surface;
  keep direct Python VT/Windows staged behind AVUI-BCK-014 and do not invent
  persistence/control formats owned by missing spec files 10–16.

### M4k-6 — AVUI/Python shared tag predicates and live index (COMPLETE, 1080 C++ / 305 Python tests green; M4 ACTIVE)

- Added the native normalized tag model: strict ASCII grammar after NFC and
  trim/fold, 64-character total and 32-character segment bounds, typed error
  reasons with source context, immutable `Tag`/`TagAssignment`, the closed
  config/code/theme/plugin provenance set, namespace inspection, and guarded
  `sys`/`avui` assignment. All 27 committed cross-language normalization cases
  execute directly against Python (AVUI-TAG-001…005).
- Added a structural `TaggableNode` contract and case-insensitive registered-
  type registry, then the one shared immutable predicate AST/`Matcher` for tag,
  prefix, ID, registered type, any, pseudo-state, and provenance atoms with
  `!` > `,` > `|` precedence and grouping. The compiler implements compact
  type/tag/state sugar, exact diagnostic positions and severity, provably-empty
  linting, and hard 512-character / 64-atom / 16-OR / 8-depth rejection without
  truncation. All 66 existing C++ selector truth-table cases run unchanged in
  Python (AVUI-TAG-007…011).
- Added exact/trailing-glob/any event patterns and the bounded combined
  `event-pattern@query` compiler. Widget-targeting compilation accepts only an
  absent pattern or `*`, while subscription matching requires a real origin
  whenever a query half exists (AVUI-TAG-012, AVUI-EVT-013).
- Added `TagIndex` with identity-safe per-node assignment snapshots, exact-tag,
  namespace-member, ID, and registered-type maps; monotonic one-transaction
  generation updates; `RuntimeQueue` internal-lane posting helpers; mounted-
  forest preorder ranks; multi-authority removal; and immutable query results.
  Its planner selects the smallest indexed positive term, unions plannable OR
  branches, records all candidates/residuals/generation/result count, names
  tree-scan fallback, and always emits surviving mounted nodes in deterministic
  document/overlay-stack order. A detached-but-still-linked unmounted subtree
  is explicitly excluded even from fallback scans (AVUI-TAG-013…015,
  AVUI-DOM-008).
- Added 14 focused tests covering the 93 shared corpus records, normalization
  authority, AST equivalence/reasons, all complexity boundaries, reusable live
  matchers, combined selectors, queue visibility, generation/no-op behavior,
  multi-provenance removal, unmount safety, planner diagnostics, ranks, and
  overlay mount order.
- Final verification: 1080/1080 core C++ GoogleTests, all 1124 CTest
  registrations, and 305/305 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict package mypy, generated-schema drift, and
  `git diff --check` are clean.
- Next: implement the native Python style layer over this shared predicate
  contract: semantic tokens/patch resolution, bounded style selectors and
  descendant matching, compiled themes/non-color indicators/glyph degradation,
  then the fixed node/part/state resolution chain. Continue into layout/widget
  foundations after style is connected to the frame pipeline.

### M4k-7 — AVUI/Python semantic style/theme engine (COMPLETE, 1080 C++ / 321 Python tests green; M4 ACTIVE)

- Added semantic token names and tables, typed color references and immutable
  style patches, field-wise patch resolution, and closed diagnostics for bad or
  missing token references. The existing frozen `Style` record now has the
  complete capability degradation ladder: truecolor, CIE76-nearest xterm-256,
  16/8 system colors, and attribute-only mono (AVUI-STY-001/004).
- Added the restricted style selector surface for Type, `.class`, `#id`,
  pseudo-state, compound, and whitespace-descendant matching. It compiles each
  compound through the M4k-6 predicate core, preserves diagnostic positions,
  rejects syntax outside the style surface, and enforces the shared
  512-character and eight-descendant bounds. All 12 shared selector-consumer
  records now run directly against Python (AVUI-STY-002, AVUI-TAG-011/024).
- Added mutable authoring `Theme` values and immutable `CompiledTheme` output:
  versioned `avui.theme/v1` canonical JSON round-trip, closed attribute/glyph/
  border names, class and class-part rules, declaration-ordered tag rules,
  fixed state overlays, and validation that every color-distinguished state
  has an attribute, glyph, or border indicator and that ASCII glyphs always
  exist. Light/heavy/double/rounded/dashed Unicode sets degrade deterministically
  to ASCII when UTF-8 is unavailable or explicitly disabled
  (AVUI-STY-003/005/006).
- Added the fixed defaults → class → tag → instance → disabled → stale → error
  → selected → focus resolution chain plus class-part resolution, with
  field-wise later-wins merge matching the native C++ truth tables. `StyleEngine`
  provides identity-safe node/part caching, cache statistics, subtree/tree and
  capability invalidation, resolved-state indicators, and glyph access
  (AVUI-STY-003/004).
- Connected `StyleEngine` to frame-pipeline stage 2. Structural changes clear
  style resolution state; queue-bound theme swaps atomically replace the
  compiled theme, bump a monotonic theme epoch, clear cached styles, promote
  damage to full, and repaint on the next frame. The backend-neutral epoch seam
  lets curses clear and restart its indexed color-pair cache exactly once per
  change before that same frame consumes the full-repaint request
  (AVUI-STY-007, AVUI-REN-007).
- Added 16 focused regression tests for CIE76 reference colors and degradation
  ladders, token diagnostics, selector surface/truth/corpus parity, theme
  validation and canonical serialization, non-color and ASCII behavior, fixed
  base/part/state resolution, cache invalidation, queue-bound theme changes,
  pipeline stage 2, and curses pair-cache reset/idempotence.
- Final verification: warning-clean build, 1080/1080 core C++ GoogleTests, all
  1124 CTest registrations, and 321/321 Python tests with RuntimeWarnings as
  errors. Repository-wide Ruff, strict mypy over all 57 package files,
  generated-schema drift, terminal-API boundary, and `git diff --check` are
  clean.
- Next: implement the dependency-first native Python layout foundation—units,
  box model, deterministic distribution, layout nodes/inspection, overflow,
  and the mandatory stack/dock/overlay/scroll container policies—before
  starting widget contracts. Keep direct Python VT/Windows staged behind
  AVUI-BCK-014.

### M4k-8 — AVUI/Python complete layout engine and container set (COMPLETE, 1124 CTest / 349 Python tests green; M4 ACTIVE)

- Added the five orthogonal core state enums needed by native widgets and
  layout participation, including the exact visible/hidden/collapsed
  distinction. Added immutable, bounded `cells`/`percent`/`fr`/`*`/`auto`/
  `fill`/`minmax` lengths with canonical spelling, strict parsing, JSON
  round-trip, absolute/bound resolution, and closed range diagnostics
  (AVUI-STA-001, AVUI-LAY-001).
- Added sum-exact integer track distribution in fixed → percent → auto →
  fractional/fill order, declaration-stable weighted residue, monotone growth,
  minimum/cap enforcement, deterministic shrink, explicit trailing slack, and
  over-constraint reporting. Added edge/box resolution, border-only/dot
  collapse presentation, once-per-epoch collapse tracking, the six overflow
  policies, reduced-motion marquee behavior, and the shared centered
  application too-small fallback (AVUI-LAY-003/004/006…008).
- Added the abstract `LayoutNode`/`LayoutContext` contract, complete derivation
  records and canonical inspection JSON, root and nested constraint → measure
  → arrangement chains, overflow/source/cause metadata, duplicate-ID
  rejection, and the reusable bounded fixed-point `LayoutEngine`. Settlement
  retains stable geometry; non-settlement emits deterministic per-pass
  participant diagnostics and presents the previous stable snapshot or first
  pass without unbounded iteration (AVUI-LAY-005/009/010).
- Added production policies for all settled containers: vertical/horizontal
  Stack, declaration-ordered Dock, clipped absolute Overlay, one-child Scroll,
  weighted grow/shrink/aligned Flex, explicit/implicit/spanning Grid, one-child
  box-model Frame, active-only ViewStack, and weighted minimum-constrained
  SplitPane with persisted exact-cell divider resizing. Collapsed children,
  box insets, measurement/arrangement agreement, inspection records, bounds,
  and degenerate shapes are handled by every policy (AVUI-LAY-002/011).
- Connected an optional layout root/engine pair to Python frame-pipeline stages
  3–4. The pipeline owns final-settle inspection, chooses accurate initial/
  resize/mount/content invalidation causes, applies fallback geometry before
  paint on oscillation, preserves legacy measurement for independent mounted
  roots, clears stale inspection on fallback frames, detaches safely on root
  unmount, and shares the canonical too-small presentation. Layout pass and
  oscillation results are published in immutable frame metrics.
- Added 28 tests: unit/parser/distribution truth tables and randomized
  properties; box/collapse/fallback/overflow decisions; reference geometry for
  every policy; span, child-count, bound, and resize failures; deterministic
  nested inspection; convergence, diagnostic, one-pass, last-stable, and
  too-small engine behavior; and end-to-end pipeline settlement/fallback.
- Final verification: warning-clean native build, all 1124 CTest registrations,
  and 349/349 Python tests with RuntimeWarnings as errors. Repository-wide
  Ruff, strict mypy over all 68 package files, generated-schema drift,
  terminal-API boundary, and `git diff --check` are clean.
- Next: implement the dependency-first native Python widget foundation from the
  settled C++ M3a contract—owned tree/lifecycle, reactive properties,
  invalidation, tag/style/layout/paint integration, focus hooks, and the typed
  registry—before porting baseline controls. Keep direct Python VT/Windows
  staged behind AVUI-BCK-014.

### M4k-9a — AVUI/Python typed reactive properties (COMPLETE, 1124 CTest / 357 Python tests green; M4 ACTIVE)

- Added all seven invalidation classes plus rich changed/unchanged/rejected
  assignment status and the complete typed `PropertyDeclaration`: explicit
  runtime type, initial value, normalization/validation, equality policy,
  invalidation class, serialization/config eligibility, and optional custom
  JSON decode/encode. Default erased assignment is strict (`bool` never passes
  as `int`), numeric widening to float is explicit, normalize results are type-
  checked, and failed conversion/validation retains the old value
  (AVUI-STA-003/005).
- Added `PropertyCoordinator` with identity-safe, lifetime-bound property
  registration, duplicate rejection, sorted lookup/inspection, configurable-
  only construction assignment, runtime erased assignment, exact invalidation
  and diagnostic accounting, and sinks that only mark work—never draw or touch
  a backend. Hostless properties remain fully validated and observable.
- Added ordered typed and erased observers with monotonic IDs, snapshot-safe
  add/remove during delivery, a process-wide single-writer notification stack,
  the exact depth-16 bound, actionable property-chain cycle/depth diagnostics,
  and target-local rollback on rejection or observer exception. Defensive
  copies prevent callers or observers from mutating stored reactive state
  outside assignment (AVUI-STA-006).
- Added nested `PropertyTransaction` scopes: values apply immediately, the
  outermost commit flushes each property once in first-change order, observers
  see pre-transaction → committed values, set-then-revert is a true no-op, and
  explicit/destructor/context-manager commit is idempotent. Property close is
  idempotent, unregisters safely, removes deferred references, and allows a
  later same-name declaration.
- Added eight dense tests covering declaration flags and type errors,
  validation/normalization/equality, invalidation routing, ordered/removable/
  erased/snapshot observers, committed/nested/net-zero transactions, cycle and
  depth rejection, typed config/runtime assignment and inspection, custom JSON
  conversion, defensive mutable-value handling, exception rollback/stack
  restoration, hostless operation, duplicates, close, and replacement.
- Verification: 357/357 Python tests with RuntimeWarnings as errors,
  repository-wide Ruff, strict mypy over all 70 package files, generated-schema
  drift, and `git diff --check` are clean.
- Next: complete the remaining native widget foundation over these properties:
  `Widget` dual interfaces, owned `WidgetTree` lifecycle/reparent/invalidation,
  presentation state, tag/style/layout/paint/focus integration, inspection and
  persistence declarations, and the typed registry/factory contract.

### M4k-9b — AVUI/Python widget/tree/presentation/registry foundation (COMPLETE, 1124 CTest / 385 Python tests green; M4 ACTIVE)

- Added immutable validated `WidgetConfig` and the native `Widget` common
  contract: stable ID/provenance/type/style role, authority-scoped live tags,
  lifecycle/visibility/enablement/availability state, closed pseudo-state
  projections, validated per-type interaction dimensions, focusability and tab
  order, box/min/max geometry, pure extension hooks, bounded painting, cursor
  delegation, semantic event emission, instance/part style resolution,
  reactive-property hosting, declared JSON-only persistence fields, structural
  diagnostic paths, percent-encoded addresses, and read-only complete
  inspection (AVUI-WID-001/004…006, AVUI-DOM-006/007).
- Resolved Python's lack of C++ overloads with one private, stable
  `_WidgetLayoutNode` adapter: the public `Widget` remains the existing
  `Paintable` and structural `TaggableNode`, while `layout_node()` exposes the
  exact `LayoutNode` measure/arrange/child/box/inspection view. This preserves
  both existing engine interfaces without varargs dispatch or changes to the
  pipeline contracts.
- Added the owned `WidgetTree` with whole-subtree create-before-insert and
  duplicate-ID preflight, exact UNMOUNTED → MOUNTED → DISPOSING → DISPOSED
  gates, bounded chained preorder lifecycle batches, once-per-mount ready,
  effective visibility edges, scopes, root/child/overlay mount, dependent
  overlay teardown, unmount ownership return, explicit mounted-state-preserving
  reparent, cycle guards, deterministic preorder lookup, and synchronous
  disposal. Tag/type indexes, style invalidation, frame damage/layout-root
  attachment, overlay/router order, focus reevaluation, normalized event
  factories/sinks, and diagnostics are explicit non-owning service seams
  (AVUI-WID-003, AVUI-REN-009, AVUI-TAG-013).
- Added the complete data-widget presentation machine: Normal plus Empty,
  Loading, Stale, Degraded, Error, Unavailable, and PermissionDenied; fixed
  distinct non-color placeholders, configured empty text, display-safe error
  summary, transition observation, freshness mapping, availability/stale style
  projection, paint invalidation, state-entry hooks, ordinary focusability, and
  semantic inspection (AVUI-WID-007…010).
- Added the deterministic typed `WidgetRegistry`: strict lowercase-hyphenated
  external names and uppercase-leading type spellings, zero/config-aware
  factories, bounded schema/origin/type/state/capability/slot metadata,
  matching schema-document `$id`, required/preferred plus fallback validation,
  immutable registration records, both-origin duplicate/override diagnostics,
  sorted enumeration, runtime factory-result checks, inert unknown-name lookup,
  class registration, a process-default instance, and the spec-shaped Python
  `@register(...)` decorator (AVUI-WID-002/032/035).
- Added 28 focused cases covering exact lifecycle order, large lossless hook
  batches, construction/duplicate atomicity, scope cancellation, disposal and
  stale-hook gates, reparent/index/visibility truth tables, tag/state/
  interaction/persistence/inspection/address behavior, dual-interface layout
  and real pipeline integration, event/focus/router service seams, all seven
  golden presentation states and projections, registry grammar/metadata/
  conflict/validation/config/decorator/factory behavior, and inert unknown
  names.
- Final verification: warning-clean native build, all 1124 CTest
  registrations, and 385/385 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 74 Python package files,
  generated-schema drift, terminal-API boundary, and `git diff --check` are
  clean.
- Next: port the eight baseline native Python controls dependency-first over
  this complete foundation, beginning with Label and the container widget
  wrappers, then Button/ProgressBar and the text/data controls. Interaction
  routing/focus/commands should be ported as real shared services before a
  control needs them; do not replace those contracts with local stubs.

### M4k-10 — AVUI/Python Label and core container widgets (COMPLETE, 1124 CTest / 396 Python tests green; M4 ACTIVE)

- Added the native `avui.widgets` package and a complete Label/Text control.
  Its nine typed declarative properties cover text, alignment, ellipsis,
  grapheme-count `max_length`, selectability/focusability, and marquee mode,
  speed, and gap. Measurement and paint share first-line/newline-marker rules,
  Unicode 15.1 grapheme segmentation, display-cell widths, start/end/middle or
  marker-free fitting, wide-footprint-safe clipping, alignment, full-text
  accessibility inspection, and closed property validation (AVUI-WID-012,
  AVUI-TXT-005).
- Added the real scheduler-backed marquee: `WidgetTreeConfig.scheduler` is an
  optional non-owning runtime service without disturbing prior positional
  config fields; Label arms only while mounted, active, enabled for marquee,
  and not under reduced motion. Ticks run only through lane 3, use exactly
  `ceil(speed)` invalidations per second, advance loop/bounce windows without
  splitting wide graphemes, damage only the content rect when overflowing,
  reset on mode/speed/enable changes, pause across suspend, and retain the
  scheduler reference long enough for queued detach cleanup. Reduced motion
  never arms a new timer and renders a static end ellipsis.
- Added `Stack`, `Dock`, `Overlay`, and `ScrollView` as native Widget wrappers
  over the already-complete policies. They preserve stable type/style-role
  defaults, validate and expose their policy state, forward frame geometry to
  measure/arrange, and paint descendants through a content-rect sub-painter
  while folding dropped-write accounting back into the parent. Sparse
  track/edge/extent/placement setters fill with the normative defaults and
  invalidate the correct layout class (AVUI-LAY-002/011, AVUI-REN-004).
- ScrollView retains the caller's raw request across pre-layout or changing
  extents, exposes the freshly clamped effective offset/viewport/content
  extent, measures the selected axes without viewport clamping, lays its first
  visible child at full intrinsic extent, assigns any extra visible children
  zero extent as the C++ policy does, and clips all descendant painting to the
  viewport. Its inspection record carries the effective scroll geometry.
- Added schema-backed, state-versioned `core` registration records and an
  atomic preflight `register_baseline_widgets()` entry point for `dock`,
  `label`, `overlay`, `scroll-view`, and `stack`. Factories are config-aware,
  container metadata is exact, unknown names remain inert, and no partial
  registration occurs when any target name is already owned.
- Added 11 focused Python truth tables covering grapheme/wide-cell fitting,
  all Label truncation/alignment/failure states, typed properties and
  inspection, queue-mediated marquee lifecycle and reduced motion, exact
  Stack/Dock/Overlay geometry, sparse setter validation, retained/clamped
  ScrollView geometry and dropped-write accounting, extra-child behavior, and
  registry metadata/factories/atomicity, and native Label/Stack integration
  through the real layout/frame/headless-backend pipeline.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 396/396 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 79 Python package files,
  generated-schema drift, the widget terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: implement native Python Button and ProgressBar. Port the shared command,
  focus, and normalized input-routing services before Button consumes them;
  ProgressBar can proceed over the current property/render foundation. Then
  continue dependency-first into the baseline text and virtualized data
  controls.

### M4k-11 — AVUI/Python registered transforms and ProgressBar (COMPLETE, 1124 CTest / 407 Python tests green; M4 ACTIVE)

- Added the native `avui.data.TransformRegistry` registered-name service. Its
  mutation and lookup surface is bounded and deterministic; application is
  total, defensively copies exact JSON values at both boundaries, rejects
  non-finite/non-JSON values and malformed argument objects as data errors,
  contains thrown or malformed custom functions, and preserves structured
  success/failure results. It supplies all 14 C++ registered built-ins:
  `to_number`, `round`, `scale`, `clamp`, `format_fixed`, `percent`,
  `format_bytes`, `format_time`, `path`, `coalesce`, `map`, `filter`,
  `project`, and `not`. Higher-order map/filter operations can compose only
  registered transforms; paths have explicit character and segment ceilings
  (registered-transform portion of AVUI-DAT-035).
- Added the optional non-owning `WidgetTreeConfig.transform_registry` service
  after the existing scheduler field, preserving earlier positional
  construction compatibility. Widgets can now consume exactly the registry
  installed by their runtime host rather than constructing a private or
  privileged formatter environment.
- Added the native `ProgressBar` data widget and all eight typed declarative
  properties: finite `min`/`max`/`value`, `clamp_policy`, `indeterminate`,
  `label`, registered `formatter`, and core-1.0 horizontal `orientation`.
  Default clamp behavior, error-policy rejection, observer reconciliation,
  and `set_range()` transaction ordering preserve atomic valid state even when
  both endpoints cross the prior range. Config defaults force a non-focusable
  `progressbar` role and no activation command (AVUI-WID-016).
- Determinate painting covers zero-span ranges, exact fill/track/label parts,
  theme-selected glyphs, centered cell-safe text, compact numeric formatting,
  formatter failure text, accessible value/range text, and complete
  inspection diagnostics. It integrates the seven DataWidget presentation
  states without leaking normal progress content through loading/empty/error
  projections.
- Indeterminate animation uses the shared 100 ms Scheduler cadence and only
  advances through the runtime queue while mounted, active, unsuspended, in
  normal presentation state, and not under reduced motion. Suspend, unmount,
  disposal, state changes, and lost demand cancel the owned timer; reduced
  motion renders the normative static busy marker and `working…` text.
- Expanded atomic `register_baseline_widgets()` metadata/factories to the six
  real types `dock`, `label`, `overlay`, `progress-bar`, `scroll-view`, and
  `stack`. Added 11 focused truth tables covering total transform behavior and
  every built-in, registered-only higher-order composition, defensive-copy and
  path bounds, ProgressBar clamp/error/atomic ranges, exact render goldens,
  formatter/accessibility/inspection behavior, presentation states, queued
  animation gates, reduced motion, and registry construction.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 407/407 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 82 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: port the shared normalized input, command/keymap, focus-manager, and
  event-router/path services from M2d into native Python, then implement Button
  on those real services. Do not add widget-local command, focus, or routing
  substitutes. Continue dependency-first into TextInput/TextArea/TextView and
  the virtualized ListView/Table substrate afterward.

### M4k-12a — AVUI/Python keymap and semantic command substrate (COMPLETE, 1124 CTest / 416 Python tests green; M4 ACTIVE)

- Added the runtime-owned Python `EventEmitter`, which stamps immutable Event
  records from one application sequence source and monotonic Clock, defensively
  copies JSON payloads, preserves normalized modifier/phase validation, and
  supports explicit trace propagation for command lifecycles
  (AVUI-EVT-001/002).
- Added the backend-neutral `avui.input` stable key identity layer. `KeyChord`
  normalizes the closed modifier set and canonical modifier order, accepts the
  exact letter/digit/printable-punctuation, named editing/navigation, and
  F1…F24 base-key table, round-trips ambiguous `+` chords, and rejects unknown
  or malformed spellings. This is the normalized key/chord contract consumed
  by backends and routing; raw escape-byte decoding remains correctly owned by
  backend-specific adapters (AVUI-EVT-004/005).
- Added all six Table 5.10 Keymap layers and phase-one effective-binding
  resolution. View, modal-scope, focused-widget ancestor, and scoped user
  override matching are exact; false predicates neither fire nor shadow;
  same-layer/scope conflicts retain both provenances unless state predicates
  are explicitly mutually exclusive; tracked removal is precise. Ctrl+Q, F10,
  and Ctrl+\\ emergency bindings are permanently present and unshadowable
  (AVUI-CMD-003/004, AVUI-EVT-009).
- Added the complete semantic `CommandRegistry`: closed namespaced metadata,
  exact JSON typed argument schemas, required/unknown-field validation,
  document-first declarative alias chains with bounded cycle detection,
  fixed/invocation argument precedence and live target resolution, plus
  application → view/scope → widget-local handler precedence. Enablement
  queries execute predicates only, never handlers (AVUI-CMD-001/002).
- Invocation contains handler exceptions and malformed results, inherits or
  deterministically assigns a correlation ID, emits immutable direct-phase
  `command.invoked/completed/failed/cancelled` records, redacts declared or
  target-private text only in records, fans lifecycle events to detachable
  observers, and owns correlated pending completion/cancellation without
  exposing callable identities in data. All input, alias arguments, handler
  results, metadata, and event projections cross defensive exact-JSON
  boundaries.
- Added nine focused truth tables for chord grammar and round trips, layer/
  scope/predicate resolution, conflicts/exclusivity/tracking/emergencies,
  command registration and typed validation, enablement isolation, handler
  precedence, alias merge/target/cycle behavior, record-only redaction, async
  observers/completion/cancellation, and exception containment.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 416/416 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 87 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: port the central FocusManager and two-phase EventRouter over the Widget
  node/tree contracts, wire those concrete services into WidgetTree while
  retaining compatibility with existing embedding callbacks, then implement
  Button on the shared command/focus/routing stack.

### M4k-12b — AVUI/Python central focus manager (COMPLETE, 1124 CTest / 423 Python tests green; M4 ACTIVE)

- Added the application-central `FocusManager` and structural `FocusNode`
  contract. Eligibility evaluates the exact mounted, effective-visibility,
  enabled, available, active-scope, and widget-policy six-tuple. Traversal
  orders positive `tab_index` values first and stably preserves declaration
  order, wraps at scope boundaries, and derives `FOCUSED`/`FOCUS_WITHIN`/
  `UNFOCUSED` solely from the manager (AVUI-FOC-001…003).
- Focus changes deliver the normative cancellable `focus.request`, old-target
  `focus.out`, leaving/entering ancestor `focus.within`, and new-target
  `focus.in` sequence with exact address/reason payloads. Veto leaves state
  unchanged. A shared depth bound contains pathological focus feedback and
  reports one diagnostic with its request chain per delivery cycle
  (AVUI-FOC-006, AVUI-EVT-008).
- Eligibility loss relocates by the old document-order anchor: next eligible,
  previous eligible, declared default, focusable root, then first traversal
  candidate; exhaustion clears focus and diagnoses. Python's explicit
  `notify_unmounted()` lifecycle hook clears every scope/root/default/focused
  strong reference before widget detachment, providing the same no-dangling-
  focus guarantee as C++ destruction observers (AVUI-FOC-004).
- Added complete focus-scope history, atomic suspend/restore for view switches,
  and stale-target/root sanitization. Modal scopes drive UNTRAPPED → TRAPPING
  → TRAPPED → RESTORING transitions, select declared/first/root initial focus,
  unwind empty traps, reject and count outside focus requests, restore nested
  modal history in reverse order, and implement reject/dismiss outside-pointer
  policy with post-restoration callbacks (AVUI-FOC-005/007).
- Added opt-in geometric navigation with strict directionality and
  deterministic primary-distance, perpendicular-distance, then traversal-rank
  tie-breaking (AVUI-FOC-008).
- Added seven focused truth tables covering every eligibility term, tab order
  and wrap, derived state, precise event/within ordering and veto, relocation
  exhaustion, scope/modal history and outside policies, empty-trap unwind,
  spatial movement, suspension and unmount sanitization, and recursive
  oscillation containment.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 423/423 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 89 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: port the two-phase EventRouter over Widget nodes, Keymap,
  CommandRegistry, and FocusManager; wire those concrete services into
  WidgetTree and its unmount lifecycle; then implement Button on that shared
  activation path.

### M4k-12c — AVUI/Python event router and concrete WidgetTree interaction wiring (COMPLETE, 1124 CTest / 430 Python tests green; M4 ACTIVE)

- Added the shared `EventNode` structural contract, pointer-policy enum, and
  root-to-node/preorder/effective-visibility/subtree helpers. Composed-root hit
  testing walks topmost roots and later children first, rejects zero-area and
  hidden/unmounted nodes, honors parent clipping, and distinguishes transparent
  subtrees from children-only targets (AVUI-EVT-010, AVUI-DOM-003).
- Added the two-phase `EventRouter` with immutable-event/mutable-context
  controls. Exact/trailing-glob/any handlers run capture root→leaf, target,
  then bubble leaf→root; handled, default prevention, and propagation stopping
  remain orthogonal. Handler/default-action exceptions are contained,
  diagnosed with event identity, and surfaced as correlated direct
  `widget.error` records while later handlers continue. Nested dispatch is
  bounded and diagnosed once per cycle (AVUI-EVT-006…008).
- Key routing consumes the phase-one Keymap effective set, semantic commands,
  widget-type defaults, Enter/Space activation, repeat suppression, and final
  `input.key.unhandled` delivery in the normative order. Ctrl+Q/F10/Ctrl+\\
  emergency commands run before every widget handler and also work without a
  focused widget. Command contexts inherit target, view/scope, and trace IDs
  (AVUI-EVT-009/012, AVUI-CMD-001/003).
- Added composed hit routing, physical hover projection independent of
  capture, press-owned pointer capture, eligibility cancellation with a
  synthetic release, exact press/release-target click pairing, focus-before-
  activation, and modal outside-press reject/dismiss integration. Text/paste
  handlers retain original input while password-capable targets redact only
  the journal projection (AVUI-EVT-010…012).
- Extended the common Widget node surface with pointer policy, clipping,
  pointer-hover inspection, and privacy capability defaults. `WidgetTreeConfig`
  now accepts concrete CommandRegistry/FocusManager/EventRouter services after
  all prior fields, validates service identity, wires focus events and command
  lifecycles through the router, synchronizes composed roots, derives focus
  state/focused widget directly, routes widget-origin events, and purges focus,
  capture, hover, and handler references before unmount. Existing embedding
  callbacks remain compatible; reparenting now re-evaluates active-scope
  eligibility.
- Added seven focused truth tables covering route order/flags/stopping,
  keymap/default/unhandled/activation/repeat/emergency paths, exception and
  depth containment, complete hit-test policy, capture/hover/cancellation and
  click convergence, modal/privacy/direct/unmount behavior, plus real Widget/
  WidgetTree focus-veto, root-sync, unmount-relocation, command-lifecycle, and
  widget-event integration.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 430/430 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 92 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: implement native Python Button on this now-complete shared interaction
  stack, including properties/mnemonics/rendering, command dispatch and async
  busy correlation, optional modal confirmation, warning timers, lifecycle
  cleanup, accessibility/inspection, schema-backed registration, and exact
  keyboard/pointer convergence tests.

### M4k-13 — AVUI/Python Button and modal-confirmation contract (COMPLETE, 1124 CTest / 436 Python tests green; M4 ACTIVE)

- Added the native `Button` with the complete seven-property surface: text,
  normalized semantic command/alias, exact-JSON object arguments, closed
  default/primary/danger variant, confirmation prompt, declarative disabled,
  and runtime-only busy state. Variant tags and orthogonal pressed/busy
  interactions project through the common Widget style/focus machinery.
- Mnemonic parsing treats the first unescaped `&` as structural, preserves
  `&&`, renders a themed underline only while its grapheme remains visible,
  and shares the unmarked label with accessibility. Measurement and painting
  reproduce the C++ bracket/state-glyph/ellipsis contract, including themed
  unavailable, busy, and disabled fallbacks (AVUI-WID-013).
- All keyboard, pointer, and programmatic activation converges through the
  widget-local `widget.activate` semantic command. The Button dispatches its
  bound command with copied typed JSON arguments and shared target/view/scope/
  trace context, emits `widget.activated` only for accepted dispatches, and
  prevents repeat or outside-release double activation through EventRouter.
- Correlated pending commands own runtime busy/disabled state until an exact
  completed/failed/cancelled lifecycle record arrives. A widget-scoped
  Scheduler timer emits one diagnostic after the configurable warning
  threshold and is cancelled on completion or teardown.
- Added the runtime-only `ModalConfirmationService` protocol and immutable,
  defensively copied `ConfirmationRequest`. Confirmation resolution is posted
  back through the input lane, rejection/cancellation has no command side
  effect, malformed service results fail closed, and unmount cancels pending
  ownership before detaching service, command-observer, and router-handler
  references (AVUI-WID-014).
- `WidgetTreeConfig` now carries the optional confirmation service and bounded
  command-warning interval after all older fields, preserving positional
  compatibility. Button is exported publicly and registered as the seventh
  real baseline Python widget with its existing closed schema and focusable
  metadata.
- Six focused tests cover exact mnemonic/accessibility painting, the complete
  property/JSON/registry contract, keyboard/pointer/programmatic convergence,
  async busy/warning/completion, accept/reject/missing-service/unmount
  confirmation paths, and defensive confirmation data ownership.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 436/436 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 94 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: port native Python `TextInput` dependency-first from the complete C++
  baseline: bounded single-line editing and selection, grapheme/cell cursor
  motion, default key actions and semantic edit commands, focused cursor
  contribution, password privacy/redaction, clipboard injection boundary,
  validation/accessibility/inspection, schema registration, and lifecycle
  cleanup. Reuse the existing text, focus, router, command, and queue services;
  add only shared seams the control demonstrably requires.

### M4k-14 — AVUI/Python TextInput (COMPLETE, 1124 CTest / 450 Python tests green; M4 ACTIVE)

- Added the typed `TextValidatorRegistry`: only namespaced semantic names are
  accepted, replacement is explicit, lookup is inert, and enumeration is
  deterministic. Validators remain runtime callbacks and never enter config
  or serialized state.
- Added the runtime-checkable `ClipboardService` read/write contract. It is an
  injected local capability only; no terminal or process API crosses into the
  widget layer.
- `WidgetTreeConfig` now appends optional validator-registry and clipboard
  services after all existing fields, validates them, and exposes them to
  mounted controls without weakening positional compatibility.
- Added the complete seven-property `TextInput`: sanitized single-line value
  and placeholder, read-only/password policy, registered validator name,
  signed-64-bit grapheme maximum, and controlled/uncontrolled mode. Editing,
  deletion, selection, home/end, and ASCII/non-ASCII word traversal operate in
  the pinned extended-grapheme domain and never split a cluster.
- Registered all eight shared `text.*` semantic commands with typed/sensitive
  arguments and widget-local enablement. Text, paste, normalized keyboard,
  pointer drag, and focus events converge through the command/router stack;
  controlled edits emit the exact candidate without mutating model authority.
- Validation is registered-name-only, contains callback exceptions and
  malformed results, counts every failure, bounds/sanitizes public diagnostics,
  drives style/accessibility state, and never executes declarative code.
- Password mode masks by grapheme, blocks clipboard and persistence, redacts
  input/paste journals even when pre-registered command metadata omits a
  sensitivity marker, emits only length-bearing safe payloads, removes values
  from inspection/accessibility, and replaces validator detail with a fixed
  diagnostic. Clipboard faults fail closed with no candidate disclosure.
- Added grapheme/cell horizontal cursor keeping, pointer selection, focused
  nested-root cursor contribution, placeholder/read-only/selection/invalid
  themed painting, accessibility metadata, persistence declaration rules,
  safe inspection, and complete handler/service teardown.
- Exported TextInput/TextInputMode and registered `text-input` as the eighth
  real native Python widget with its existing closed schema and focus metadata.
- Fourteen focused tests (three service plus eleven control tests) cover the
  service boundaries, full Unicode edit/word/property contract, command and
  clipboard convergence, controlled mode, bounded hostile paste, pointer/
  scroll/cursor behavior, validator failure modes, end-to-end password record
  non-disclosure, render goldens, read-only/disabled/fault paths, nested cursor,
  persistence, registry metadata, and unmount cleanup.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 450/450 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 95 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: port the shared bounded multiline `TextBuffer` and wrap-cache substrate
  dependency-first, then build native Python TextView and TextArea over it.
  Preserve the C++ retention/sanitization/search/highlight/edit contracts and
  reuse the completed clipboard, text, render, focus, command, and router seams.

### M4k-15 — AVUI/Python bounded text substrate (COMPLETE, 1124 CTest / 466 Python tests green; M4 ACTIVE)

- Added immutable public `TextBufferConfig`, `TextLine`, `TextBufferPoint`,
  `TextBufferChange`, `WrappedTextRow`, and cache-stat records plus closed
  `TextWrap`, `TextAlign`, and change-kind enums. Configuration enforces a
  positive signed-64-bit line bound and enough per-line bytes for the visible
  truncation marker; public positions and identities remain explicitly
  non-negative and records cannot mutate behind a cache key.
- Added `TextBuffer` as the shared bounded multiline store. It retains 10,000
  stable monotonic line IDs by default, preserves unaffected identities and
  revisions, exposes exact cumulative dropped/truncated/replacement/NUL
  accounting, supports explicit whole-line front consumption, and publishes
  deterministic reset/mutate/append/insert/erase/evict notifications with
  detachable snapshot observers.
- Arbitrarily split raw bytes pass through the existing incremental UTF-8
  decoder. Split code points and CRLF are joined correctly, incomplete input
  produces one visible replacement on finish, NUL is replaced and counted,
  and every line remains byte-bounded at the 64 KiB default with a
  grapheme-safe visible marker.
- The incremental terminal-data filter retains only complete SGR sequences for
  a future explicitly designated view. OSC/DCS/SOS/PM/APC, non-SGR CSI,
  character-set controls, oversized sequences, and incomplete escape tails are
  dropped across arbitrary chunks and embedded newlines; the ordinary plain
  projection strips even retained SGR and sanitizes remaining controls.
- Grapheme-domain `replace` handles reversed/clamped ranges and sanitized
  multiline insertion, preserves every unaffected line exactly, reports
  structural changes in order, respects both retention and byte limits, and
  returns a stable insertion-end point or a deterministic retained clamp when
  the result itself is evicted.
- Added `TextWrapCache` for none/character/word wrapping in pinned Unicode
  grapheme/cell space. One active `(wrap, content_width)` layout is cached by
  stable line ID + revision; unrelated line entries survive, actual layout or
  explicit line invalidation is counted, wide graphemes make progress in a
  one-cell viewport, and cached rows are immutable.
- Python's immutable public records initially made per-code-point append
  quadratic. The final path batches accepted data in bounded 4 KiB fragments,
  maintains retained byte lengths separately, and still flushes exactly at
  line/escape boundaries. A 1 MiB hostile single-line probe completes while
  retaining exactly one bounded, marked line instead of growing memory.
- Exported the complete substrate from `avui.widgets`. Sixteen focused tests
  cover decode chunking/accounting, newline normalization, grapheme-safe hard
  truncation, retention and stable IDs, observer snapshot/detach behavior,
  all wrap modes and cache invalidation, hostile incremental terminal data,
  stable single/multiline replacement, no-op/reversed/stale ranges, immutable
  records, closed enums, and invalid bounds.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 466/466 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 96 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: implement native Python `TextView` over this exact substrate, including
  stable scroll/follow anchoring, bounded search, highlights, selection/copy,
  SGR opt-in styling, presentation states, commands, accessibility,
  persistence, rendering, and lifecycle teardown. Port `TextArea` only after
  that read-only consumer proves the shared view/navigation seams.

### M4k-16 — AVUI/Python TextView (COMPLETE, 1124 CTest / 479 Python tests green; M4 ACTIVE)

- Added the native virtualized `TextView` data widget over the M4k-15 bounded
  buffer. Its six typed, config-eligible properties cover word/character/no
  wrapping, alignment, tail following, line numbers, explicit ANSI parsing,
  and selection; the ninth baseline factory registration is focusable and
  reuses the existing closed declarative schema.
- Stable `(line_id, wrap_row)` anchors survive unrelated appends, line
  mutation, front eviction, rewrap, gutter-width changes, and resize. Row,
  page, document, wheel, and no-wrap horizontal navigation are bounded; user
  scroll-up pauses follow, reaching the bottom or the semantic follow command
  resumes it, and both transitions publish the specified events.
- Search sanitizes and flattens queries, retains at most 1 KiB of complete
  graphemes, performs the C++ contract's deterministic ASCII case fold, caps
  retained matches at 100,000, indexes matches by stable line ID for visible-
  row painting, navigates wrapped grapheme boundaries correctly, and exposes
  match count/current/truncation through events, commands, inspection, and log
  accessibility semantics.
- Pointer drag selection is grapheme-domain and stable across retained lines;
  multiline copy uses the injected clipboard service and fails closed with a
  bounded diagnostic. Disabling selection, entering the empty presentation
  state, reset, or eviction of either endpoint clears the selection without
  retaining stale model identities.
- Rendering remains O(visible rows) apart from explicitly bounded search and
  highlight setup. Ordered highlight rules target dynamic `highlight-<name>`
  style parts with later rules winning on overlap; search is underlined,
  current match and selection use reverse-video non-color distinctions, and
  line numbers use a dim attribute. ANSI interpretation is off by default;
  the opt-in path maps only the substrate-retained SGR to styles while OSC and
  other terminal controls never reach text, clipboard, export, or painting.
- Added all specified semantic operations: row/page/document/horizontal
  scrolling, search/next/previous, wrap cycling, follow toggle, model export,
  and copy, plus keyboard and pointer routes. Mounting injects command/router/
  clipboard services, unmount removes every handler, and disposal also detaches
  the weak buffer observer; presentation states, persistence declarations,
  inspection counters, accessibility, and dynamic style parts are complete.
- Extended `TextWrapCache` with validated stable-ID retention so eviction
  removes only departed line entries and accounts invalidations without
  disturbing cached retained lines.
- Thirteen focused tests cover deterministic wrapping/alignment/gutters,
  follow events, bounded search and commands, Unicode boundaries, SGR/OSC,
  ordered highlight overlap, pointer selection and clipboard faults,
  navigation/export/detach, presentation states, cache mutation/layout/
  eviction behavior, public validation, registry/disposal, and monochrome
  distinctions. Final verification is warning-clean: native build, all 1124
  CTest registrations, and 479/479 Python tests with RuntimeWarnings as
  errors. Repository-wide Ruff, strict mypy over all 97 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: implement native Python `TextArea` over the proven multiline buffer,
  wrapping, selection, clipboard, focus, command, router, and rendering seams.
  Preserve editor-specific `EDITING`, decode-failure, mutation, and cursor
  contracts without duplicating the read-only view's navigation machinery.

### M4k-17 — AVUI/Python TextArea (COMPLETE, 1124 CTest / 492 Python tests green; M4 ACTIVE)

- Added native `TextArea` as the editable AVUI-WID-015 half. It is correctly a
  plain `Widget`, not a `DataWidget`, and owns typed wrap/alignment/line-number/
  selectable properties, `EDITING` and selection interaction projections, a
  stable scroll-anchor persistence declaration, multiline `textbox`
  accessibility, and a focused descendant bar-cursor request. The tenth native
  baseline factory registration uses the existing closed `text-area` schema.
- All mutation converges on `TextBuffer.replace`: text input, Enter, arbitrary
  UTF-8 bytes, multiline paste, backward/forward deletion across line joins,
  selected replacement, and cut. Cursor and selection positions use stable
  line IDs plus grapheme indices, preserve unrelated line identities, never
  split combining/emoji/wide clusters, inherit line and retention bounds, and
  emit exact `text.changed` records with the resulting value, cursor, dropped-
  line count, and truncation count.
- Horizontal movement crosses logical line boundaries. Vertical and page
  movement traverse cached visual rows while retaining the preferred display
  cell; line/document boundaries, no-wrap horizontal keeping, wheel/document
  viewport scrolling, pointer positioning, resize, and cursor visibility all
  use the same on-demand stable-anchor traversal. Extreme deltas converge on a
  document edge behind the one-million-step work bound.
- Rendering covers none/character/word wrapping, all alignments, line-number
  gutters, ordered later-wins highlight rules, bounded search/current-match
  styles, selection reversal, horizontal clipping, and monochrome non-color
  distinctions. TextArea always consumes the sanitized plain projection: OSC,
  non-SGR controls, and retained SGR bytes never become editable/display text.
- Search shares TextView's sanitized 1 KiB query, ASCII-fold/non-ASCII-exact
  matching, 100,000-match cap, and per-line paint index, then selects the
  current grapheme range so the result is immediately editable. Next/previous
  wrap, `view.searched`, inspection, export, and accessibility counts are
  complete.
- Added the full semantic command and input surface: insert/delete, logical and
  visual movement, page/boundary movement, select/copy/cut/paste, view scroll,
  search, wrap cycle, and typed text export. Existing TextInput/TextView command
  metadata remains mounting-order compatible. Clipboard faults, disabled and
  unavailable edits, invalid arguments, and stale buffer points fail closed;
  unmount removes handlers and disposal also detaches the weak buffer observer.
- Thirteen focused tests cover multiline Unicode mutation and stable IDs,
  routed input/events, preferred-cell movement, pointer cut/paste, exact
  wrapping/gutters/alignment/selection/highlights, search/export/accessibility,
  focused cursor placement, line-local cache invalidation and eviction,
  disabled/unavailable/clipboard/lifecycle faults, hostile overlong input,
  boundary/scroll commands, external retention clamps, validation, registry
  metadata, and non-color styles.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 492/492 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 98 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: establish the native Python keyed-list, stable-key virtualization,
  selection, and registered item-renderer prerequisites, then port `ListView`;
  follow with Table.

### M4k-18 — AVUI/Python collection model and virtualization substrate (COMPLETE, 1124 CTest / 509 Python tests green; M4 ACTIVE)

- Added the first coherent native Python Table 7.18 model foundation rather
  than hiding widget-local state inside ListView: exact model kinds and merge
  policies, immutable merge outcomes, observable/addressable `Model` and
  atomic `RecordModel` contracts, `KeySource`, typed scalar and object models,
  ordered `KeyedListModel`, host-backed `SelectionModel`, and the application-
  owned `ModelRegistry`. Tree/table/validation/stream model implementations
  remain later explicit model slices; no placeholder implementations were
  introduced for them.
- Model values are defensively copied exact finite JSON. Type diagnostics keep
  booleans distinct from numbers; stable-key identity likewise treats JSON
  `true` separately from numeric `1` while unifying equal integral/float JSON
  numbers. Path reads/writes are bounded and arrays never grow implicitly.
- Standalone model observers deliver synchronously. Registry-owned models gain
  canonical percent-encoded `avui://app/{app}/model/{id}` addresses and post
  one latest-value-coalesced notification on the provider/data runtime lane;
  observers re-read the final version after an atomic mutation.
- Keyed-list upsert replaces in place and new keys append. Replace and upsert
  batches skip/count malformed records, collapse duplicates deterministically
  to the last arrival at the first arrival's position, count collisions, and
  notify exactly once. Append is rejected for unique keyed lists. All public
  projections are isolated so callers cannot corrupt the key index.
- Selection cursor and insertion-ordered selected keys must exist in the host,
  are bounded to 4096 entries, preserve surviving keys across replacement and
  sorting, prune removed keys on host notification, and detach explicitly.
- Added pure 32-bit-domain `VisibleRange` computation and bounded render-window
  iteration, stable-key scroll/cursor anchors that survive insertion/sort and
  re-anchor nearest on eviction, plus deterministic bounded logical
  `SelectionSet`. Geometry, callback results, keys, and out-of-domain inputs
  fail closed rather than wrapping Python integers.
- Added the registered-name `ItemRendererRegistry` using the shared command-ID
  grammar, deterministic enumeration, explicit overwrite, and `WidgetTree`
  injection. ListView and Table can now share one trusted callback boundary.
- Corrected the existing C++ `KeyedListModel::replace_all` path: it previously
  admitted duplicate declared keys despite Table 7.18. Direct replacement now
  uses the same first-position/last-value collision rule and counter as atomic
  replace merge, with a regression assertion in the native model suite.
- Seventeen new Python tests cover exact JSON/type/key domains, scalar/object
  mutation, defensive isolation, keyed ordering/merge algebra/counters,
  selection retention/pruning/bounds/teardown, registry addresses and queue
  coalescing, visible windows, anchors, selection sets, renderer registration,
  and WidgetTree service validation.
- Final verification is warning-clean: native build, all 1124 CTest
  registrations, and 509/509 Python tests with RuntimeWarnings as errors.
  Repository-wide Ruff, strict mypy over all 100 Python package files,
  generated-schema drift, the Python terminal-API boundary scan, and
  `git diff --check` are clean.
- Next: implement native Python `ListView` over this now-real collection
  substrate, including filtering/sorting, O(visible) painting, stable identity,
  selection/activation/typeahead, commands/input, accessibility, inspection,
  export, lifecycle cleanup, and the eleventh baseline registration.

### M4k-19 — AVUI/Python native ListView (COMPLETE, 1126 CTest / 531 Python tests green; M4 ACTIVE)

- Added native `ListView` as a real `DataWidget` over either an injected
  `KeyedListModel` or a correctly owned default model. All specified selection,
  sort, filter, filter-case, count, empty-text, and item-renderer properties are
  typed, validated, observable, and schema-backed; `list-view` is the eleventh
  native Python baseline registration.
- The view maintains a model-index vector without mutating source order. It
  implements stable ascending/descending/natural sorting and smart/sensitive/
  insensitive substring, fuzzy, and regular-expression filtering. A private
  bounded regular-language engine handles literals, classes, groups,
  alternation, anchors, and bounded quantifiers with explicit parse, nesting,
  repetition, and per-search work limits instead of exposing catastrophic
  backtracking.
- Cursor, selection, and scroll are distinct keyed domains. Selection survives
  filtering/sorting and prunes only keys removed from the model; cursor identity
  remains attached to a temporarily filtered record and restores when visible.
  Explicit navigation adopts the visible fallback. Regression cases cover the
  valid falsey keys `0`, `false`, and `""`, plus injected empty collections.
- Keyboard, pointer, semantic command, activation, selection, paging,
  scrolling, and sanitized bounded typeahead paths converge on the same state
  transitions and event records. Timer ownership, command/router handlers, and
  model observers detach through the widget lifecycle.
- Painting materializes only viewport rows, applies cursor/selection/match/count
  parts, clips and ellipsizes hostile renderer output, and keeps custom item
  callbacks behind the registered renderer service. The 100,000-row regression
  renders only five rows for a five-line viewport.
- Loading, empty, normal, and error presentations remain distinct. Inspection,
  persistence identity, accessibility option fragments with logical positions,
  filtered/sorted export, renderer failures, and teardown are all explicit and
  covered rather than stubbed.
- Corrected native C++ parity while closing the slice. `ListView` now retains a
  hidden cursor identity across filtering and exposes visible versus persisted
  cursor keys separately. `KeyedListModel` now maintains an exact typed-scalar
  index for lookup, replacement, sorting, and merge collapse; this removes the
  prior quadratic 100,000-row fixture path while preserving first-position/
  last-value duplicate semantics and distinguishing booleans from numbers.
- Twenty-two focused Python cases and fourteen focused native keyed-list/
  ListView cases cover the new behavior. Final verification is warning-clean:
  native build, all 1126 CTest registrations, and 531/531 Python tests.
  Repository-wide Ruff, strict mypy over all 102 Python package files,
  generated-schema drift, terminal-API boundary scans, and `git diff --check`
  are clean.
- Next: implement native Python `Table` over the shared keyed model,
  virtualization, selection, renderer, style, command, input, accessibility,
  inspection, export, and lifecycle foundations. Do not leave a thin ListView
  wrapper in place of Table's specified column/filter/sort contract.

### M4k-20 — AVUI/Python bounded record buffer and TableModel (COMPLETE, 1126 CTest / 541 Python tests green; M4 ACTIVE)

- Added the native Table 7.15 `RecordBuffer` with a 10,000-record default and
  explicit 1..1,000,000 bound, per-buffer monotonic sequence identities,
  cumulative ingested/dropped/summarized accounting, stable in-place
  replacement, binary sequence lookup, bounded consumption, and defensive
  exact-finite-JSON isolation.
- All four declared eviction policies are concrete: drop-oldest preserves the
  newest bounded tail, drop-newest visibly refuses and counts new records,
  block returns backpressure without loss, and summarize collapses evicted runs
  into one count-bearing marker whose original sequence remains stable. Model
  consumers receive a live read-only `RecordBufferView`; they cannot bypass
  model notifications by mutating retention directly.
- Added immutable typed `ColumnMeta` with stable names, closed JSON types,
  width/sort/filter/header/hidden metadata, exact JSON round-tripping, unique
  declarations, and the required match between a table's row key and column
  catalog.
- Added observable `TableModel` as the real Table 7.18 record model. Rows live
  in the bounded buffer, expose isolated buffered-record projections, and use
  exact typed-scalar row-key identity. Atomic replace/append/upsert merges keep
  cumulative malformed/collision counts; upsert collapses duplicate arrivals,
  replaces in place without changing sequence identity, and appends new keys
  under the configured retention policy.
- Ten focused tests cover bounds/type rejection, every eviction outcome,
  summary-marker identity, defensive projections, column validation, exact
  boolean-versus-number keys, stable-sequence upsert, atomic notifications,
  replacement/append eviction, and block-policy applied counts. All 541 Python
  tests, repository Ruff, strict mypy over 103 package files, schema drift,
  terminal-boundary/placeholder scans, and diff checks are green; C++ remains
  unchanged at 1126 passing registrations.
- Next: implement native Python `Table` over this substrate, including the
  complete sampled/sticky width algorithm, asynchronous stable multi-sort,
  bounded global/per-column filtering, two-dimensional keyed interaction,
  pinned horizontal layout, localized cell failure, accessibility, export,
  and deterministic teardown.

### M4k-21 — AVUI/Python native Table (COMPLETE, 1127 CTest / 559 Python tests green; M4 ACTIVE)

- Added native `Table` as a real `DataWidget` over injected or safely owned
  `TableModel` state. Immutable widget-facing column, sort, cell-key, and
  restricted conditional-style records validate the closed column/type/width/
  renderer surface; the existing closed `table` schema and focus metadata now
  back the twelfth native baseline registry factory.
- Row identity is exact and total. Declared finite scalar keys distinguish
  booleans from numbers and preserve falsey values; retained malformed rows use
  their monotonic buffer sequence internally and expose the specified
  `{ "$seq": n }` surrogate. Cursor, scroll, row selection, and bounded cell
  selection survive model replacement, retention, sorting, and temporary
  filtering without collision or dangling identity.
- Global and per-column filters combine with AND semantics. Substring matching
  is deterministic ASCII-insensitive; regular expressions support per-pattern
  `!` negation, compile diagnostics, a 256-row uniform hostile-pattern probe,
  and the fixed per-row budget. Registered row/cell renderers remain the only
  callback seam, and missing/invalid renderer configuration stays an inline
  presentation error rather than executing declarative code.
- Stable multi-key sorting implements explicit direction and null policy. A
  mounted table copies only the requested key values into an immutable snapshot,
  orders that snapshot on a process-shared bounded worker, and reconciles the
  generation-safe result through provider lane 2 with sorting-state projection
  and correlated command completion. Saturation is explicit and never falls
  back to the UI writer. Filtered/sorted export remains pure data and performs
  no file I/O.
- Column layout implements fixed/percent/auto/fr/fill/minmax tracks, a visible-
  first uniform sample capped at 1,000 by default, sticky sampled widths,
  debounced visible-overflow recomputation, manual resize/autowidth, deterministic
  widest-first shrink to minima, horizontal scrolling, and frozen pinned
  columns. Painting formats only visible rows and columns, clips every cell,
  applies header/sort/zebra/cursor/selection/conditional/error parts, surfaces
  surplus fields on request, and localizes bad types or renderer failures to
  the affected cell.
- Keyboard, pointer, wheel, header-sort, separator-drag, selection, activation,
  resize, filter, sort, autowidth, and export paths converge through the shared
  command/router services. Logical grid accessibility, persistence declarations,
  defensive inspection, presentation states, model observation, pending-sort
  cancellation, timers, and handler teardown are covered explicitly.
- Closing the slice also corrected native C++ parity: `Table` retains a hidden
  logical cursor through filtering, exposes logical versus visible cursor keys
  separately, clears the hidden anchor only on explicit navigation or true
  model removal, and covers falsey key `0` with a regression test.
- Eighteen focused Python cases cover exact painting, registration/defaults,
  injection, filters/bindings/regex faults, async multi-sort, two-dimensional
  input, sampled autowidth, shrink/pinning, 100,000-row O(visible) renderer
  invocation, malformed/falsey identity, cell-local failures, export/teardown,
  accessibility, and presentation states. Final verification is warning-clean:
  all 1127 CTest registrations and 559 Python tests pass; repository Ruff,
  strict mypy, schema drift, terminal-boundary/placeholder scans, and diff
  checks are clean.
- Next: completed as M4k-22 below.

### M4k-22 — AVUI/Python full-catalog and overlay pipeline integration (COMPLETE, 1127 CTest / 561 Python tests green; M4 ACTIVE)

- Added one exact native Python headless golden that creates every one of the
  twelve baseline widget/container types through `WidgetRegistry`, composes
  them through real Stack/Dock/Overlay/ScrollView ownership, mounts the whole
  forest in `WidgetTree`, and drives the production `LayoutEngine`, ten-stage
  `FramePipeline`, and transactional `HeadlessBackend`. The settled eight-row
  frame, two-pass non-oscillating layout, zero dropped paint writes, complete
  mounted factory set, empty diagnostics, idle convergence, blank unmount
  repair, and deterministic disposal are all asserted.
- Added the missing cross-layer overlay proof rather than duplicating the
  existing unit coverage. An owner-bound modal overlay now runs from
  `WidgetTree` into the pipeline's private transparent layer and the router's
  ordered roots in one test; it verifies modal dimming, untouched/touched cell
  composition, overlay cursor/title priority, topmost `hit_test`, overlay
  removal damage, base cursor/title restoration, root-order restoration, and
  complete teardown.
- The audit confirmed that overlay composition, capability arbitration,
  footprint damage, ordered root hit testing, and dependent-overlay ownership
  were already implemented; no speculative runtime rewrite was needed. The
  new integration cases close the former proof gap and would catch a broken
  tree-to-pipeline or tree-to-router seam.
- Final verification remains warning-clean: all 1127 CTest registrations and
  561 Python tests pass; repository Ruff, strict mypy, generated-schema drift,
  terminal-boundary/unfinished-code scans, and diff checks are clean.
- Next: begin the next dependency-complete native Python data-runtime slice by
  porting the specified provider envelope/lifecycle/registry/manager core from
  M3b. Keep acquisition queue-mediated and bounded, cover one-instance/many-
  consumer fan-out and freshness, and establish the provider seam before
  adding parser/process execution or live bindings.

### M4k-23 — AVUI/Python provider envelope, lifecycle, manager, and native foundation (COMPLETE, 1127 CTest / 605 Python tests green; M4 ACTIVE)

- Added the exact `avui.sample/v1` Python envelope with canonical provider
  addresses, bounded int64/uint64 fields, finite JSON-only values, all four
  quality states, optional display-only wall time, deterministic sorted JSON,
  byte-exact shared-example coverage, and defensive copies on both input and
  access so one subscriber cannot mutate another subscriber's envelope.
- Added the complete Table 7.3 provider FSM and typed scheduling declaration:
  all eight states and only the nineteen legal edges; application-sequenced
  state events; provider-scope cancellation; last-good retention; manual
  refresh/restart; monotonic initial/interval scheduling; deterministic jitter;
  fixed/exponential retry; transition to `FAILED`; perpetual cap-interval slow
  probes; recovery; exact staleness crossing; and counters for samples, drops,
  malformed records, failures, restarts, probes, and polls. Throwing or invalid
  mutable poll results are normalized into contained error outcomes before
  they can change last-good state or reach a consumer.
- Added the application-owned `ProviderManager`: canonical instance addresses,
  deterministic enumeration, duplicate rejection, a fresh provider scope per
  acquisition cycle, one acquisition fanned to any number of subscribers,
  synchronous diagnostics plus bindable lane-2 state events, manager-normalized
  envelopes, latest-value coalescing, lossless non-coalesced append delivery,
  pending/late-post drop accounting, subscription lifecycle, and idempotent
  shutdown. An optional failing or invalid wall clock is contained and omitted;
  freshness remains exclusively monotonic.
- Added real `StaticProvider`, trusted code-only synchronous
  `CallableProvider`, scheduler-native `TimerProvider`, and deterministic
  virtual-clock `TestProvider`. The test provider drives values, degraded and
  non-OK outcomes, timeouts, mid-stream kills, output overflow, malformed
  records, sustained floods, waits, and sequence gaps through the production
  lifecycle/envelope/queue path. The closed stable-name registry exposes only
  these implemented factories; serialized callables are explicitly refused
  rather than represented by a stub.
- Added pure Table 7.20 freshness evaluation with binding-window precedence and
  the shared widget presentation mapping. Corrected native C++ parity at the
  boundary too: a sample becomes stale only when monotonic time *exceeds*
  `last_good + stale_after`; equality remains fresh in both realizations.
- Forty-four focused tests cover schema and immutability failures, exact FSM
  edges/events, fan-out and coalescing, queued/late drops, invalid-result
  containment, staleness and recovery, retry/backoff/perpetual probes, manual
  restart, scope teardown, timer/test-provider behavior, registry atomicity,
  and every freshness row. Final verification is green: warning-clean build;
  all 1127 CTest registrations and 605 Python tests; repository Ruff; strict
  mypy over 110 package files; generated-schema drift, new-provider unfinished-
  code/terminal-boundary, and diff checks. The documented repo-wide
  `scripts/format-check.sh` limitation remains unchanged: no pinned project
  `.clang-format` matches the existing C++ style.
- Next: port the dependency-first native Python parser and managed execution
  substrate, then implement the remaining core file/command/command-stream/
  system/channel/combined providers and connect them to live bindings. Keep
  every registry entry backed by real behavior; do not add placeholder types.

### M4k-24 — AVUI/Python total parser matrix and hostile-byte pipeline (COMPLETE, 1127 CTest / 660 Python tests green; M4 ACTIVE)

- Added the complete native Table 7.12 parser surface: `raw`, `lines`,
  `columns`, RFC-4180 `csv`, `tsv`, whole-document `json`, streaming `jsonl`,
  `regex`, `kv`, Linux `proc` stat/meminfo, and structured `passthrough`.
  `ParserSpec`, streaming `RecordParser`, drainable batches, immutable outcome
  accounting, one-shot `parse_bytes`, and `ParserPipeline` are public from
  `avui.data`. All keep-raw defaults, column maxsplit/short-row rules,
  header forms, JSON Pointer/dotted paths, strict JSONL behavior, regex
  no-match policies, KV rules, and typed proc mappings are implemented.
- Added a Python realization of `BudgetRegex` rather than calling an
  uninterruptible host regex engine. Its deliberately closed Unicode-codepoint
  grammar, bounded repeat expansion, explicit-stack backtracking VM,
  journaled captures/progress guards, named groups, multiline anchors, and
  per-record VM-step budget match the C++ contract. Pattern length/repeat
  bounds and compile-depth containment make declaration handling bounded too.
- Added the fixed hostile-byte preprocessing path with configured incremental
  codecs (`strict`/`replace`/`ignore`), an 8 MiB default/declared byte ceiling,
  stateful escape stripping across arbitrary read boundaries, OSC/DCS/SOS/PM/
  APC payload removal without retention or interpretation, control replacement,
  display-cell tab expansion, and preservation only where a tab is the
  parser's declared lexical separator. Strict decode and byte-limit failures
  become counted run errors instead of escaping a provider callback.
- Parsers enforce exact finite JSON and the sample integer domain before
  delivery. Malformed JSON/JSONL/CSV/proc/passthrough values, cyclic or
  non-JSON structured inputs, short rows, filters, and regex budget exhaustion
  all follow the declared counted skip, `_error` record, or run-error path.
  Parser declaration faults remain typed pre-run `ParserError` values.
- Reused the committed 41-case C++ JSONL corpus directly from Python and added
  54 focused Python tests for every parser, streaming drain/tail lifecycle,
  defensive passthrough copying, schema/runtime option agreement, exact JSON,
  RFC quote failures, byte-at-a-time UTF-8/CSI/OSC/control strings, alternate
  encodings, strict decode, size overflow, TSV/tab separators, regex grammar/
  captures/budgets, and arbitrary-byte totality through all eleven parsers.
  The canonical schema generator now publishes `short_rows`, typed header
  arrays, exact delimiter/quote bounds, and closed dialect/proc options.
- The audit corrected both C++ and Python bounded-regex behavior: whitespace
  class ranges are ordered for binary lookup, and repeated quantifiers such as
  `a**`/`a{2}{3}` are rejected before exponential AST expansion. Final gates
  are green: warning-clean build, all 1127 CTest registrations, all 660 Python
  tests, targeted shared-corpus/schema tests, and generated-schema drift.
- Next: implement the Python managed execution substrate (argv/cmd/shell
  declaration, tree supervision, bounded incremental stdout/stderr, timeout/
  cancellation/grace, redaction, and parser integration), then use it for real
  command/command-stream/file/system providers. Do not register a provider
  type before its complete behavior exists.

### M4k-25 — AVUI/Python managed POSIX execution and redaction (COMPLETE, 1127 CTest / 674 Python tests green; M4 ACTIVE)

- Added the closed immutable `ExecSpec` and typed `ExecResult`/`ExecOutcome`
  contract. Preferred argv execution never invokes a shell; the `cmd` spelling
  uses a native POSIX-shell lexical tokenizer that rejects unquoted pipes,
  redirects, separators, subshells, and expansions; and only explicit
  `shell=True` reaches `/bin/sh -c`. Working directory, inherited/clear
  environment, success codes, output/timeout/grace bounds, and signal values
  are defensively validated and copied.
- Added real POSIX process-tree supervision. Each child owns a new session and
  process group; stdout/stderr pipes are incrementally drained without touching
  the terminal; output is capped exactly; and truncation, timeout,
  cancellation, or sink failure runs `kill_signal` → declared grace →
  `SIGKILL` against the whole group. Capture/log/merge/ignore stderr policies,
  first-2-KiB diagnostic retention, structured display-safe error records,
  and monotonic duration/exit/signal reporting are implemented.
- Added `ProcessExecutor`, a dedicated bounded worker pool with nonblocking
  admission, explicit task cancellation, active accounting, and shutdown
  cancellation, keeping blocking spawn/supervision off the single writer.
  `SandboxHookRegistry` is a closed, thread-safe, fault-containing wrapper seam
  and is explicitly an integration point rather than a confinement claim.
- Added immutable redaction policy, deterministic sensitive-key and exact-value
  JSON/text redaction, and an incremental byte redactor that withholds only the
  longest possible match suffix so resolved secret values cannot leak across
  arbitrary process-output chunk boundaries. Redaction never mutates caller
  data and consumes exact finite JSON only.
- Fourteen focused tests cover no-shell argument preservation, tokenizer and
  declaration faults, explicit shell use, cwd/environment/exit behavior, all
  stderr modes, exact output flood truncation, incremental sinks, timeout,
  pre/in-flight cancellation, descendant-tree teardown, safe error records,
  sandbox faults, bounded-worker rejection/shutdown, JSON/text redaction, and
  every streaming secret boundary. Final gates are green: warning-clean build;
  all 1127 CTest registrations and 674 Python tests; repository Ruff; strict
  mypy over 114 package files; generated-schema drift, diff, unfinished-code,
  and terminal-boundary scans.
- Python direct Windows process ownership remains staged with the already
  documented direct Windows backend gate; C++ retains the complete Job Object
  implementation. Next: add the higher-level command declaration, exact-one-
  element parameter binding, point-of-use secret resolution, parser result
  integration, and real command/command-stream providers, then complete the
  remaining file/system/channel/combined provider matrix and live bindings.

### M4k-26 — AVUI/Python point-of-use secrets and resolved command runner (COMPLETE, 1127 CTest / 694 Python tests green; M4 ACTIVE)

- Added the native `avui.secrets` contract: closed `SecretError`, value-or-
  error `SecretResult`, value-free probe results, an injected thread-safe
  provider interface, positive resolution limits, typed failures, and a
  per-operation `SecretResolver`. Provider/path/value/output byte bounds,
  reference-count ceilings, UTF-8/NUL validation, same-run cache consistency,
  exception containment, and stable diagnostics are enforced. Inserted values
  are never rescanned, and the resolver cache never survives the operation.
- Added immutable `CommandSpec` declarations for preferred argv, no-shell
  `cmd`, and explicit shell forms, including cwd/environment, exit/kill/output,
  parser/codec/tab/input, sandbox, redaction, and parallel-cap fields. Parser
  declarations are validated at construction; `ParserSpec.options` is now a
  real read-only mapping rather than a mutable object inside a frozen record.
- `resolve_command` handles only placeholders present in the original
  declaration. Bound values stay exactly one argv element without tokenization
  or implicit quoting; cwd/environment accept secret references but not bound
  params; explicit shell mode quotes every substituted parameter/secret
  exactly once and records `shell_quoted`; and missing/type-invalid params are
  typed errors with no empty fallback. Secret values are resolved once per run
  and added to that run's exact redaction set.
- `run_command` performs resolution, cancellation checks, registered sandbox
  wrapping, process execution, exact-value byte redaction, configured decode/
  hostile-control sanitization, total parsing, record redaction, and typed
  `PollResult` construction as one operation. It contains faulty injected
  execution callbacks, re-enforces their output bound, sanitizes stderr/error
  diagnostics, preserves parser accounting, and never returns raw stdout or a
  resolved secret-bearing execution record. `CommandExecutor` owns this whole
  path on a bounded `avui-command` worker pool so secret backends cannot block
  the UI writer.
- Twenty focused tests cover the secret result/probe/provider contract,
  same-operation caching, invalid references/values, every byte/count bound,
  value-free provider faults, all execution forms, one-element metacharacter
  params, non-recursion, missing/type-invalid params, exact shell quoting,
  argv/cwd/env secret injection, output/error redaction, parser success and
  run failure, sandbox wrapping, hostile diagnostics, faulty execution seams,
  bounded-worker rejection/cancellation, off-writer lookup, and a real process.
  Final gates are green: warning-clean build; all 1127 CTest registrations and
  694 Python tests; repository Ruff; strict mypy over 116 package files;
  generated-schema drift.
- The substitution half of AVUI-DAT-016 is complete here; its rebind-cancels-
  and-reruns rule belongs to the provider lifecycle next. Implement real
  `CommandProvider` scheduling/overlap/rebinding and `CommandStreamProvider`
  batching/backpressure next, then register them only after their full runtime
  behavior is present.

### M4k-27 — AVUI/Python managed pull CommandProvider (COMPLETE, 1127 CTest / 703 Python tests green; M4 ACTIVE)

- Added the real asynchronous pull `CommandProvider` over `CommandSpec` and
  `CommandExecutor`. Construction is inert and validates its injected seams,
  sandbox-hook declaration, and required parallel cap; explicit shell use is
  surfaced through a warning sink. Starting through `ProviderManager` owns all
  process work, while the shared default executor remains bounded and blocking
  execution never runs on the single writer.
- Implemented Table 7.9 behavior through the existing provider scheduler and
  virtual monotonic clock: run-on-start/initial delay, interval-from-start or
  completion, jitter, fixed/exponential retry, slow probes, manual refresh,
  and inherited freshness projection. Executor admission failure is a typed,
  delivered provider failure rather than an unbounded queue or lost run.
- Implemented every Table 7.10 policy with exact immutable counters: default
  `skip`, one-deep `queue` with collapse counting, explicitly capped
  `parallel`, and `kill` through the command cancellation/grace path. Active
  run accounting remains exact across coalesced completions. Provider
  parameter rebinding now cancels every in-flight run and immediately starts
  the resolved replacement, completing AVUI-DAT-016 without allowing a
  superseded result to publish.
- Worker completions enter lane 2 under one provider coalescing key; the writer
  drains every completed future so coalescing cannot orphan bookkeeping.
  Lifecycle generations discard late results across stop/restart, cancellation
  is failure-neutral, queued work stays bounded, and stderr logging, parser,
  point-of-use secrets, output redaction, and sandbox wrapping all use the
  already proven command path.
- Nine focused tests cover inert validation/warnings, a real child process and
  parser through `ProviderManager`, parameter faults without execution,
  initial delay and executor rejection, rebind cancellation, all four overlap
  policies/counters, virtual-time retry/manual refresh, and stop/restart late-
  result isolation. Cancellation timing cases passed 50 consecutive stress
  runs. Final gates are green: warning-clean build; all 1127 CTest
  registrations and 703 Python tests; repository Ruff; strict mypy over 117
  package files; generated-schema drift.
- Next: implement `CommandStreamProvider` as the long-lived push/append path
  with incremental parsing, 512-record-or-50-ms batching, bounded buffers, and
  end-to-end backpressure. Keep `command`/`command-stream` out of the native
  provider registry until each registered factory constructs its complete
  runtime behavior; then finish file/system/channel/combined and live binding
  integration.

### M4k-28 — AVUI/Python bounded push CommandStreamProvider (COMPLETE, 1127 CTest / 718 Python tests green; M4 ACTIVE)

- Added `run_command_stream` and a dedicated bounded `CommandStreamExecutor`.
  Point-of-use parameter/secret resolution, sandbox wrapping, incremental
  hostile-byte sanitization/parsing, explicit-value redaction, and batch
  construction all stay off the UI writer. The real process path now supports
  callback-driven idle ticks while retaining no stdout bytes, without weakening
  the cumulative `max_output` limit or process-tree truncation behavior.
- Added exact stage-1 stream batching: at most 512 parsed records or 50
  monotonic milliseconds, whichever occurs first, plus one final tail flush.
  Parser malformed/skipped/short-row deltas travel with the batch; resolved
  values are redacted across arbitrary stdout and logged-stderr chunk
  boundaries before any caller sees them. Faulty execution, clock, parser,
  batch, and log seams are contained as typed run failures.
- Added the real push/append `CommandStreamProvider`. Its condition-protected
  `RecordBuffer` enforces `drop-oldest`, `drop-newest`, `summarize`, and exact
  source-pausing `block`; blocked readers post a drain before waiting and wake
  on consumption, rebind, or stop. One coalesced internal lane-2 flush drains
  the whole bounded batch, while manager sample delivery remains append/every-
  sample so record batches are never overwritten. Cumulative buffer drops,
  ingestion, parser counters, batch reasons, queue/executor rejection, rebind,
  and active-run gauges remain observable through defensive snapshots.
- Lifecycle ownership now covers clean interval restart, virtual-time failure
  backoff/slow probes, cancellation-neutral teardown, immediate parameter
  rebind after the old worker releases a bounded slot, and generation isolation
  across rebind and stop/restart. Stop cancels and forgets every owned
  generation and wakes a reader paused by backpressure, without retaining stale
  task objects. Explicit zero executor limits and falsey invalid factory
  services are rejected rather than silently replaced by defaults.
- Added injectable `ProviderFactoryServices`, complete schema-aligned command
  declaration factories, and stable native registrations for `command` and
  `command-stream`; neither name was exposed until both factories constructed
  their full runtime behavior. The existing command `stderr: log` path was
  hardened to redact resolved values incrementally before invoking its sink.
- Fourteen command-stream tests plus one command redaction regression cover
  size/time/final batching, real pre-exit 50 ms delivery, missing secrets,
  strict parse failure, cumulative truncation, cross-chunk stdout/stderr
  redaction, inert construction, registry services, bounded firehose/drop
  accounting, all buffer retention behavior inherited from `RecordBuffer`,
  exact block-policy draining, stop wakeup, executor rejection, retry, rebind,
  and late-generation isolation. The 14-test stream file passed 20 consecutive
  randomized-hash stress runs. Final gates are green: warning-clean build; all
  1127 CTest registrations and 718 Python tests; repository Ruff; strict mypy
  over 118 package files; generated-schema drift, new-provider unfinished-code,
  and `git diff --check` scans.
- This closes the command-stream source/buffer/lane-2 portion of Table 7.16;
  AVUI-DAT-027 remains open until the bounded per-binding and render-cap stages
  are proven through the native live binding path. Next: implement the native
  file read/tail provider over these parser/executor/buffer primitives, then
  system, channel, combined, and full live binding integration.

### M4k-29 — AVUI/Python bounded file read/tail provider (COMPLETE, 1127 CTest / 730 Python tests green; M4 ACTIVE)

- Added the native `file` implementation in `python/avui/data/file.py`, with
  public exports and complete registry integration. `read` is pull/replace;
  `tail` is push/append with the schema default 1000 ms interval. Factory
  services inject a bounded `FileExecutor` and secret provider when supplied;
  invalid declarations and explicit zero executor limits fail closed.
- Whole-file reads resolve secret-backed paths at point of use, retain only the
  configured bounded payload, parse off the UI writer, redact resolved values,
  and return a parsed record-list snapshot or a typed failure. Tail cursors
  preserve incremental decoder/parser state across sweeps, detect inode/device
  replacement and size shrink, restart at offset zero after rotation, and emit
  no sample while the source is quiet.
- Tail batches reuse the 512-record/final batching substrate and feed the
  bounded `RecordBuffer`. Drop, summarize, and exact blocking/backpressure
  behavior are wired through one coalesced lane-2 drain; stop wakes blocked
  readers and cancels owned work. Read mode has managed start/retry/refresh and
  overlap scheduling; tail failures back off and enter slow probes at the
  declared cap before recovery. Both modes keep lifecycle generations isolated
  and expose defensive counters.
- `ParserPipeline.checkpoint_stream_progress()` re-arms the byte window for a
  progressing long-lived stream only when no incomplete logical record remains;
  whole-document and open multiline CSV inputs therefore stay bounded across
  arbitrary sweep boundaries. Twelve focused tests cover declarations/registry
  services, whole-file parsing and size limits, secret failure/redaction,
  split UTF-8 and line state, safe stream-budget rearming, rotation/truncation,
  off-writer recovery, capped slow-probe recovery, quiet tailing, bounded firehose drop
  accounting, blocking drain/stop wakeup, and executor rejection. The focused
  file passed 30 consecutive randomized-hash stress runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  730 Python tests; repository Ruff; strict mypy over 119 package files;
  generated-schema drift, new-provider unfinished-code, focused formatting,
  and `git diff --check` scans. Next: implement system, channel, combined, and
  full live binding integration.

### M4k-30 — AVUI/Python closed Linux system-provider parity (COMPLETE, 1127 CTest / 738 Python tests green; M4 ACTIVE)

- Added typed `SystemMetric`/`SystemSpec`, `collect_system_metric`, and the real
  pull/replace `SystemProvider`. The stable `system` registry factory accepts
  exactly the native parity spellings `loadavg` (default) and `meminfo`; unknown
  values fail at construction rather than selecting an accidental path.
- Both fixed procfs sources reuse bounded whole-file reads and the hostile-byte
  parser pipeline. Load average is projected to finite non-negative numeric
  fields plus validated runnable/thread/PID counters. Meminfo flows through the
  total `proc` parser, preserving typed records, malformed counts, degraded
  state, and bounded byte/record metadata. Reader exceptions and invalid seam
  results become value-free typed failures.
- The provider uses the ordinary manager-owned pull scheduling, jitter, retry,
  slow-probe, freshness, envelope, and lane-2 delivery path; a deterministic
  failure/recovery test proves self-healing. Two live Linux smoke cases verify
  the production procfs path. Eight focused cases passed 25 consecutive
  randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  738 Python tests; repository Ruff; strict mypy over 120 package files;
  generated-schema drift, focused formatting, unfinished-code, and diff checks.
- Scope remains honest: the specification names CPU, memory, process,
  filesystem, and network counter categories but publishes no cross-platform
  metric names or record schema. This milestone implements the only existing
  closed native contract (`loadavg`/`meminfo`) without inventing a competing
  public format. Revisit the broader surface when the draft pins it. Next:
  implement native channel, then combined and full live binding integration.

### M4k-31 — AVUI/Python lifecycle-scoped channel provider (COMPLETE, 1127 CTest / 746 Python tests green; M4 ACTIVE)

- Added the native typed `ChannelHub` over the shared bounded combined-selector
  compiler. Event-pattern and live tag-query filtering share the existing
  `compile_combined` semantics and diagnostics; subscription identities are
  deterministic, dispatch snapshots tolerate callback-driven unsubscribe, and
  application/view/widget/provider/command scopes remove their subscriptions
  during teardown (AVUI-EVT-013/AVUI-TAG-012).
- Kept focused keyboard routing exclusive: selectors capable of matching
  `input.key.pressed` or `input.key.unhandled` are rejected with the stable
  `channel.keyboard` diagnostic, and publishing either event is refused.
  Keyboard input therefore remains solely on the central `EventRouter` chain.
- Added the real push/append `ChannelProvider`. Selected events normalize to
  `{type, payload, seq, ts_ms, source}` with `channel_seq` metadata and never
  latest-value coalesce. A fixed 1024-record drop-oldest buffer accepts
  publisher callbacks without mutating provider state off the writer, drains
  at most 128 records per lane-2 turn, preserves source order, exposes its
  immutable buffer snapshot/counters, and accounts every source eviction in
  the ordinary provider drop counter. Generation fencing discards queued
  records after stop and makes restart subscriptions fresh.
- Extended `ProviderFactoryServices` with typed `ChannelHub`/`TypeRegistry`
  injection and registered the stable `channel` factory. Declarative creation
  requires the schema-pinned non-empty `channel` selector and an application
  hub; construction never creates an accidental private bus.
- Eight focused cases cover combined selectors, keyboard and compile rejection,
  scope cleanup, unsubscribe-during-dispatch ordering, normalization/filtering,
  stop/restart isolation, a capacity-plus-three burst with newest-N retention
  and exact loss accounting, registry service validation, and failed provider
  start. The suite passed 25 consecutive randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  746 Python tests; repository Ruff; strict mypy over 122 package files;
  generated-schema drift, focused formatting, unfinished-code, and diff checks.
  Next: implement the native combined provider, then full live binding
  integration.

### M4k-32 — AVUI/Python native combined provider (COMPLETE, 1127 CTest / 754 Python tests green; M4 ACTIVE)

- Added typed `CombinedSyncPolicy` and the real `CombinedProvider` over the
  manager's ordinary single-acquisition fan-out. It accepts two or more named
  providers, defensively caches each latest sample value (including JSON null
  as a produced value), and projects deterministic member-ID mappings.
- Push `latest-all` waits until every member has produced and then emits on
  each update; push `latest-any` emits partial snapshots with null for members
  not yet observed. Pull mode only updates its cache from member fan-out and
  produces snapshots through the existing poll/manual-refresh/interval
  lifecycle. Push metadata records the triggering member.
- Member subscriptions install transactionally and roll back if any member is
  absent; stop detaches all subscriptions and restart installs exactly one per
  member. Per-instance append merge forces `CoalesceMode.NONE`, while ordinary
  replace/upsert snapshots retain their declared delivery behavior.
- Extended `ProviderFactoryServices` with typed `ProviderManager` injection and
  registered the stable `combined` factory. It validates whole `provider:`
  references against live manager entries, typed push/pull mode, and the two
  closed latest policies. `sequence-window` remains schema-recognized but is
  rejected because the draft publishes no window bound; the implementation
  does not create an unbounded join policy.
- Eight focused cases cover both push policies, true-null readiness, pull
  snapshots, append non-coalescing, stop/restart ownership, partial-start
  rollback, constructor bounds, registry services/references, and the explicit
  sequence-window refusal. They passed 25 consecutive randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  754 Python tests; repository Ruff; strict mypy over 123 package files;
  generated-schema drift, focused formatting, unfinished-code, and diff checks.
  The ten core Table 7.7 provider stable names are now native in Python. Next:
  connect the provider/model/widget path through full live binding integration.

### M4k-33 — AVUI/Python per-binding bounded queue (COMPLETE, 1127 CTest / 761 Python tests green; M4 ACTIVE)

- Added the missing Table 7.16 stage-4 `BindingQueue` substrate with the pinned
  default depth 64, immutable typed configuration/counters, and the closed
  `latest-value`, `every-sample`, `sample-every-N`, and `window` update modes.
- Implemented all declared overflow results: scalar/latest replacement and
  full-queue `coalesce-latest`, counted `drop-oldest`, and non-mutating counted
  `pause-upstream` refusal. Every push is classified as queued, coalesced,
  evicted, sampled-out, or pause-requested; every pop increments delivery.
- Window delivery consumes at most the declared positive envelope count and
  aggregates only values while preserving the first sample's sequence,
  monotonic/wall timestamps, source address, quality, and metadata. Queue
  configuration rejects zero/untagged bounds and untyped policies before use.
- Seven focused cases cover the default, all overflow paths and update modes,
  one-based sample cadence, window-envelope preservation, configuration/type
  rejection, and a 100,000-envelope slow-consumer flood. The flood proves
  exact `pushed == delivered + dropped + remaining` conservation at bounded
  depth; the non-soak corpus passed 25 consecutive randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  761 Python tests; repository Ruff; strict mypy over 124 package files;
  generated-schema drift, focused formatting, unfinished-code, and diff checks.
  Next: build the live declaration/reference/endpoint layer over this queue,
  then complete transforms, error policies, freshness, directions, and scopes.

### M4k-34 — AVUI/Python binding declaration and widget endpoint contract (COMPLETE, 1127 CTest / 787 Python tests green; M4 ACTIVE)

- Added the canonical typed `avui.binding/v1` declaration surface: all three
  directions, null/error policies (with no silent-drop spelling), transform
  chain, optional record merge/freshness/validation/location, and the exact
  bounded queue/update configuration. Parsing applies defaults and rejects
  wrong schemas, shapes, enums, non-finite/zero bounds, and fallback policies
  without a declared fallback before runtime construction.
- A dedicated sentinel distinguishes an omitted fallback from an explicitly
  declared JSON null. Declaration inputs and canonical outputs are defensive
  exact-JSON copies; canonical output includes `$schema`, stable defaults, and
  round-trips without semantic drift. `SourceLocation`, closed provider/model/
  widget references, and structured `BindingErrorRecord` projections complete
  the AVUI-DAT-032/037 inert diagnostic contract.
- Added the type-erased `PropertyAdapter` over the real Python `PropertyBase`
  seam. Assignment retains typed decode/normalization/validation, observer
  notification, and invalidation behavior. `WidgetBindingRegistry` explicitly
  exposes only selected adapters, resolves ordinary/DataWidget identities,
  returns sorted IDs, and erases all endpoint authority on unregister.
- Twenty-six focused cases cover canonical/full/default/null round-trips,
  malformed declarations, references, complete/partial error records, real
  Label assignment/invalidation/observation, DataWidget lookup, exposure and
  teardown, adapter invariants, and defensive copy behavior. They passed 25
  consecutive randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  787 Python tests; repository Ruff; strict mypy over 125 package files;
  generated-schema drift, focused formatting, unfinished-code, and diff checks.
  Next: resolve provider/model/widget endpoints and transforms against live
  registries, then add scoped delivery, failure policies, freshness, and
  one-way/to-source/two-way behavior over the existing bounded queue.

### M4k-35 — AVUI/Python live binding resolution and restricted transforms (COMPLETE, 1127 CTest / 851 Python tests green; M4 ACTIVE)

- Added the side-effect-free `resolve_binding` pass over typed optional
  provider/model/widget services. It uses longest declared-ID matching so
  dotted IDs remain addressable, parses the remaining source path once,
  resolves concrete provider/model/property/DataWidget endpoints, derives an
  omitted expected type from widget properties, and leaves subscriptions and
  values untouched.
- Resolution now rejects absent services and objects, provider targets,
  malformed source/target paths, missing widget properties, read-only model
  targets/sources, non-observable reverse widget targets, inapplicable scalar
  or keyed-list merges, and keyless upserts before runtime installation. All
  diagnostics name the binding and endpoint. Binding references also reject a
  trailing empty property path instead of silently treating it as the object.
- Promoted the closed value-transform grammar from a config-only recognizer to
  an executable immutable AST with the C++ limits: 512 source characters, 64
  parse nodes, 256 evaluation steps, and a separately bounded 10,000-step
  `match` regex. JSON literals/paths, total comparisons, short-circuit boolean
  logic, and the seven pure functions execute without Python `eval`, ambient
  names, or host access; type/arity/budget/regex failures remain values.
- Config validation now delegates to that shared compiler, removing its
  duplicate 300-line parser. `CompiledTransform` resolves each chain entry to
  either the live registered service or an immutable expression and preserves
  total transform-result behavior. All 44 shared C++ accept/reject/evaluation
  corpus rows now run in Python, including errors and hostile spellings.
- Seventeen focused resolution cases plus 47 executable-expression cases join
  the 26 declaration cases; the combined 90-case binding corpus passed 25
  randomized-hash runs. Final gates are green: warning-clean build; all 1127
  CTest registrations and 851 Python tests; repository Ruff; strict mypy over
  127 package files; schema drift, focused formatting, unfinished-code, and
  diff checks. Next: install per-binding scopes/subscriptions and lane-2 queue
  pumps, then complete null/error policies, freshness, graph cycles, and
  one-way/to-source/two-way delivery.

### M4k-36 — AVUI/Python scoped one-way binding runtime and failure policies (COMPLETE, 1127 CTest / 864 Python tests green; M4 ACTIVE)

- Added the live Python `Binding` over the already-resolved endpoints and
  existing per-binding queue. Provider, model, and observable widget sources
  install real subscriptions; model/widget synchronization is explicit after
  graph assembly. Good envelopes and synthetic model/widget samples enter the
  declared bounded queue, then one generation-guarded, coalesced lane-2 pump
  drains them. Append merges automatically strengthen the unsafe scalar
  latest-value default to every-sample delivery.
- `BindingServices` injects the runtime queue, monotonic clock, optional
  binding-kind scope, diagnostic sink, and application error boundary. Scope
  cleanup is weakly owned and calls the same idempotent `detach` path as manual
  removal; stale queued callbacks are invalidated and cannot write after
  teardown. Non-good provider samples are counted and retain the last-good
  target instead of overwriting it.
- The complete one-way delivery pipeline now performs provider path extraction,
  null skip/fallback/error policy, total registered or restricted transform
  chains, exact expected-type checks, `min`/`max`/`enum` target validation,
  typed widget assignment, scalar/object model writes, and atomic record-batch
  merges. Unchanged model/property assignments are successful deliveries, not
  false failures.
- Every failed update increments immutable per-binding counters and appends a
  structured `BindingErrorRecord` to a newest-32 inspector history before
  applying `keep-last-good`, `assign-fallback`, `mark-target-error`, thresholded
  `disable-binding`, or injected `fail-application`. Transform name/index,
  source model version or provider sequence, effective target type, config
  location, and selected policy remain visible through the diagnostic seam.
- Thirteen focused runtime cases cover provider paths, explicit synchronize,
  unchanged targets, all null/error policies, transform and validation facts,
  bounded history, scope/queued-work teardown, append backpressure, and
  non-good envelopes; the file passed 25 randomized-hash runs. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 864 Python
  tests; repository Ruff; strict mypy over 128 package files; generated-schema
  drift, focused formatting, unfinished-code, and diff checks. The documented
  repo-wide formatter limitation remains unchanged. Next: add provider
  freshness projection/timers, then application-owned graph cycles/addressing
  and atomic one-way-to-source/two-way echo suppression. Until that layer is
  installed, the low-level runtime explicitly rejects reverse directions
  rather than activating only half a declaration.

### M4k-37 — AVUI/Python live binding freshness and monotonic stale timers (COMPLETE, 1127 CTest / 871 Python tests green; M4 ACTIVE)

- Provider-backed `DataWidget` bindings now subscribe to both sample and
  lifecycle streams and immediately project the no-sample-yet row as loading.
  Good samples clear display-safe provider errors and restore normal state;
  degraded/error samples increment their dedicated counter, preserve the
  last-good property value, and project the existing non-color
  degraded/error presentation plus availability semantics. Recovery clears
  both the marker and its message.
- Freshness uses only the injected monotonic clock and shared Table 7.20
  evaluator. A declared binding `stale_after` is converted to the millisecond
  domain with bounded positive resolution and takes precedence over the
  provider window; otherwise the provider window is used. The timer fires at
  `last_good + window + 1`, so equality remains fresh and only the exact
  exceeded crossing becomes stale (AVUI-DAT-038/039).
- Each stale deadline is scheduler-owned under the binding scope, generation
  guarded, cancelled/rearmed on lifecycle/sample changes, and explicitly
  cancelled by detach. A new good sample after binding-level staleness restores
  normal presentation and starts a new window even while the provider itself
  remains `READY`. A declared override for a provider/DataWidget binding now
  fails before subscription when an embedding omits the scheduler, preventing
  a silently incomplete runtime.
- Binding construction now registers its weak scope cleanup before source
  subscription and unwinds that cleanup plus any partial subscriptions if an
  observer installation fails. This keeps already-good late provider bindings
  and their immediately armed timers teardown-safe without retaining the
  binding object.
- Seven focused freshness cases join the thirteen delivery cases: initial
  loading/good projection, exact binding-over-provider and provider-default
  crossings, scheduler precondition, stale recovery/rearm, degraded retention/
  recovery, failed-provider message/availability, and detach-time cancellation.
  The 20-case file passed 25 randomized-hash runs. Final gates are green:
  warning-clean build; all 1127 CTest registrations and 871 Python tests;
  repository Ruff; strict mypy over 128 package files; generated-schema drift,
  focused formatting, unfinished-code, and diff checks. Next: add the
  application-owned binding engine with canonical addresses, validation and
  dependency-cycle diagnostics, then install echo-safe one-way-to-source and
  two-way flow.

### M4k-38 — AVUI/Python application-owned binding graph (COMPLETE, 1127 CTest / 883 Python tests green; M4 ACTIVE)

- `BindingEngine` now owns one application's live bindings and exposes stable
  sorted identity, lookup, size, explicit synchronize/remove/close operations,
  and canonical percent-encoded `avui://app/{app}/binding/{id}` addresses.
  Validation checks resolution, duplicate IDs, addressability, and graph
  cycles without installing observers or allocating scopes.
- Every successful addition receives its own `ScopeKind.BINDING` child before
  subscription. Constructor or subscription failure tears that child down;
  removal, engine close, and application-root teardown detach observers and
  timers idempotently. A binding address is immutable after its single engine
  assignment, and graph maps are mutated only after construction succeeds.
- Dependency edges use fully resolved provider/model/widget IDs, including
  declared IDs containing dots, rather than ambiguous raw reference prefixes.
  Deterministic DFS rejects cycles involving distinct bindings with the
  endpoint path in the `binding.cycle` diagnostic while preserving the legal
  paired flows of a single future two-way binding. Candidate rejection is
  atomic and leaves the existing graph untouched.
- The direction- and path-aware reverse walk follows enabled bindings
  transitively from a widget to every upstream provider, deduplicating shared
  providers and returning sorted IDs. This is the native Python dependency
  seam required by group `refresh-providers`; per-engine diagnostic sinks and
  an overridable fail-application boundary are wired into newly owned
  bindings, with the default boundary transitioning the application to
  `FAILED` when legal.
- Twelve focused graph cases cover canonical addresses, sorted identity,
  validation-only behavior, synchronization, duplicate/cycle atomicity,
  dotted IDs, transitive reverse lookup, teardown/close behavior, application
  failure escalation, and invalid Unicode/address segments. The graph/runtime
  pair passed 25 randomized-hash runs. Final gates are green: warning-clean
  build; all 1127 CTest registrations and 883 Python tests; repository Ruff;
  strict mypy over 129 package files; generated-schema drift, focused
  formatting, unfinished-code, and diff checks. Next: install target
  observation, write-back, and echo suppression for `one-way-to-source` and
  `two-way` bindings.

### M4k-39 — AVUI/Python reverse/two-way bindings and path-aware echo suppression (COMPLETE, 1127 CTest / 893 Python tests green; M4 ACTIVE)

- Live bindings now install only the observers implied by their declared
  direction: `one-way` observes the source, `one-way-to-source` observes only
  the target, and `two-way` observes both. Target widget properties and target
  models write their current value directly back through writable widget/model
  source adapters; write-back failures enter the same counted, bounded
  diagnostic and error-policy pipeline with an absent provider sequence.
- Forward target assignments, record merges, fallback assignments, and reverse
  source writes run under one synchronous applying guard. Model notifications
  can be queue-delayed and are object-wide, so each model endpoint also keeps
  an isolated last-seen path value: self-generated notifications and unrelated
  field changes are suppressed, while a newer external value coalesced behind
  a self-write still propagates. This makes two-way bindings between distinct
  paths on the same model deterministic without an echo delivery.
- Reverse-only synchronization is intentionally inert; explicit synchronize
  remains a forward graph operation. Detach now removes source widget/model,
  target widget/model, provider, and timer subscriptions together, clears
  endpoint snapshots, and remains retry-safe after partial construction.
  Both explicit detach and binding-scope/application teardown are covered for
  the reverse observers.
- Cycle construction now models the flows that actually execute: reverse-only
  declarations contribute no invented forward edge. The graph connects
  overlapping parent/child endpoint paths, rejects one-way self/overlap loops,
  and still permits exactly the inverse pair belonging to one non-overlapping
  two-way binding. Diagnostics remain deterministic and name every involved
  resolved endpoint and binding.
- Ten focused direction/cycle cases join the previous 32 graph/runtime cases:
  model↔widget, model↔model, widget↔widget, reverse-only behavior, asynchronous
  self-notification suppression, distinct paths on one model, reverse failure
  diagnostics, explicit/scope teardown, actual-direction cycle edges, legal
  single two-way flow, and parent/child cycle rejection. The 42-case pair
  passed 25 randomized-hash runs. Final gates are green: warning-clean build;
  all 1127 CTest registrations and 893 Python tests; repository Ruff; strict
  mypy over 129 package files; generated-schema drift, focused formatting,
  unfinished-code, and diff checks. Next: audit the remaining staged Python
  runtime against the published spec and take the next dependency-ready gap.

### M4k-40 — AVUI/Python Checkbox, RadioGroup, and Toggle runtime parity (COMPLETE, 1127 CTest / 918 Python tests green; M4/M5 ACTIVE)

- Added native `Checkbox` and `Toggle` over one shared boolean-control
  contract while preserving distinct registered types, `checkbox`/`switch`
  style and accessibility roles, `[ ]`/`[x]` versus `<off>`/`<ON>` indicators,
  checked/validity interaction dimensions, style parts, inspection, and
  serializable checked-state persistence. Label and command properties enforce
  the published UTF-8 byte and semantic-command bounds; checked, label,
  command, invalid, and disabled are all declaratively configurable and use
  ordinary live property adapters.
- Physical Space/Enter and pointer release already converge through the shared
  EventRouter activation contract. Mounted controls install only their
  widget-local `form.toggle` handler, dispatch a configured state-change
  command before mutation, accept completed or pending dispatch, retain and
  diagnose the old value on immediate failure, emit correlated
  `form.value_changed` only after commit, suppress repeat-key activation, and
  detach handlers on unmount/dispose. Disabled and unavailable activation is
  total and state preserving.
- Added the group-owned `RadioSelectionModel` and native `RadioGroup`. Option
  decoding is closed and atomic, rejects duplicate or malformed values, and
  enforces 1024-option, 128-byte value, and 64-KiB label bounds. Each group
  owns independent value/cursor state; option replacement retains a still-
  valid selection or clears it, arrow navigation skips disabled entries, and
  Space, pointer, and programmatic selection share the rollback-safe
  `form.select_option` path. Painting and inspection expose cursor, checked,
  disabled, invalid, empty, and radiogroup/radio accessibility states without
  relying on color.
- Added the separate staged `FORM_CONTROL_WIDGET_NAMES` registration surface
  and three schema-backed, config-aware factories. The normative twelve-name
  baseline remains unchanged. Focused tests exercise configuration, strict
  bounds, rendering, command failure/pending/alias behavior, keyboard and
  pointer convergence, owned selection, accessibility, persistence,
  lifecycle teardown, factory conflict atomicity, binding adapters, and one
  real multi-control headless pipeline frame. The 25-case file passed 25
  randomized-hash runs.
- Final gates are green: warning-clean build; all 1127 CTest registrations and
  918 Python tests; repository Ruff; strict mypy over 130 package files;
  generated-schema drift, focused formatting, terminal-boundary,
  unfinished-code, and diff checks. Next: port native Python `TreeView` and
  its bounded indexed tree-model substrate from the published C++ contract,
  then continue the remaining staged widget parity surface.

### M4k-41a — AVUI/Python bounded indexed TreeModel substrate (COMPLETE, 1127 CTest / 922 Python tests green; M4/M5 ACTIVE)

- Added native `TreeModel` with the published one-million-node bound, declared
  exact-JSON scalar identity, boolean/number separation with JSON numeric
  equivalence, insertion-stable node/root/sibling order, O(1)-average indexed
  lookup, and defensive value/inspection projections. The model is exported
  through the public Python data surface and satisfies `KeySource` directly.
- Single-node insertion, atomic sibling batches, whole-subtree removal, and
  subtree reparenting emit exactly one change notification on success. Empty
  batches are successful no-ops. Duplicate/malformed keys, missing parents,
  bounds, and cycles reject before mutation; Python exposes these programmer
  errors as `ModelError`, while missing lookup/removal remains total. All
  structural traversals are iterative, so deep trees do not consume Python's
  recursion stack.
- Four focused cases cover structure/order, move/cycle/removal behavior,
  batch atomicity/bounds/notification counts, exact typed key identity,
  projection isolation, and invalid declarations/mutations. The 19-case data-
  model file passed 25 randomized-hash runs. Final gates are green: warning-
  clean build; all 1127 CTest registrations and 922 Python tests; repository
  Ruff; strict mypy over 130 package files; generated-schema drift, focused
  formatting, unfinished-code, and diff checks. This substrate is consumed by
  the complete native Python `TreeView` milestone immediately below.

### M4k-41b — AVUI/Python native TreeView runtime parity (COMPLETE, 1127 CTest / 938 Python tests green; M4/M5 ACTIVE)

- Added native `TreeView` over injected or owned `TreeModel` instances. Its
  iterative preorder projection retains stable cursor, scroll, selection, and
  expansion identity across moves/removals; exposes parent/child, page, edge,
  expand/collapse/toggle, mouse-disclosure, wheel, and selection behavior
  through widget-local semantic commands; and keeps disclosure clicks from
  moving the logical cursor. Empty-state reconciliation is total; unmount
  detaches command/router handlers and dispose additionally detaches the model
  observer.
- Lazy leaf hints are exact booleans only. Expansion publishes branch-scoped
  loading events; failure sanitizes/bounds one retryable error without changing
  the widget's global presentation state; retry returns the branch to loading;
  completion performs one atomic child batch and resolves empty completions as
  leaves. Invalid child batches restore the loading state and re-raise the
  model's `ModelError`; completion of a non-loading branch is a total `False`.
  External child delivery also resolves an active loading branch.
- Painting is O(viewport), uses exact ASCII/light/heavy/double/rounded/dashed
  connector semantics with capability-safe ASCII degradation, grapheme-safe
  64-KiB labels, independent loading/error style parts, and non-color
  selection/cursor indicators. Accessibility exposes only viewport items with
  tree level, sibling position/set size, expansion, selection, cursor, and
  branch state; inspection exposes bounded branch/projection/anchor state.
- Added the separate `TREE_WIDGET_NAMES`/registration surface, leaving
  `BASELINE_WIDGET_NAMES` exactly unchanged. `lazy`, `indent`, and `connectors`
  are schema-backed live properties usable through ordinary binding adapters;
  the owned-model constructor accepts its declared node key. The factory is
  covered through a real headless frame-pipeline commit and teardown.
- Sixteen focused cases cover the byte-exact golden, keyboard/pointer command
  convergence, identity reconciliation, lazy success/failure/retry/atomicity,
  event scoping, external completion, accessibility, properties/bounds,
  factories/conflicts, bindings, lifecycle, and a 100,001-row projection with
  five-row paint/inspection. The non-large suite passed 25 randomized-hash
  runs. Final gates are green: warning-clean build; all 1127 CTest
  registrations and 938 Python tests; repository Ruff; strict mypy over 131
  package files; generated-schema drift, focused formatting, terminal-boundary,
  unfinished-code, and diff checks. Next: port the staged native Python
  `Select`, `Menu`, and `CommandPalette` surfaces dependency-first over the
  existing overlay/focus/command infrastructure.

### M4k-42a — AVUI/Python native choice-surface runtime core (COMPLETE, 9 focused Python tests green; M4/M5 ACTIVE)

- Added one shared `ChoiceSurface` implementation and public `Select`, `Menu`,
  and `CommandPalette` classes over injected or owned `KeyedListModel`
  instances. Exact typed stable keys retain cursor/Select selection identity;
  Select/palette use bounded incremental case-insensitive filtering, while
  Menu uses bounded prefix typeahead with a lifecycle-owned reset timer.
- Popup roots are real owner-bound overlays. Opening during event dispatch and
  visual removal are deferred through the bounded internal lane; modal panel
  focus traps restore the invoker before normal dismissal, outside press uses
  the central dismiss policy, owner unmount cannot leak a popup, and a rejected
  close deferral hides immediately and self-heals on reopen/teardown.
- Menu separators and flat `{parent, items}` submenu definitions validate
  atomically with globally exact typed keys, a 4096-item cap, eight-level cap,
  reachable-parent and duplicate checks. Arrow/Home/End/Enter/Escape,
  Backspace/filter text, hover, click, submenu Left/Right, and outside press
  converge on shared state transitions.
- Explicit disablement and command-registry predicates are evaluated without
  executing handlers. Navigation skips unavailable rows; accepted commands
  emit correlated chosen/invoked events and dismiss, while disabled, unknown,
  cancelled, and failed commands retain the popup with a bounded diagnostic.
  Painting is bounded to 12 rows per column and a 1000-row width sample;
  inspection exposes roles, expanded state, visible item depth, separators,
  disable reasons, submenu markers, cursor, selection, and structure errors.
  No persistence fields are declared.
- Nine focused cases cover Select filter/selection/focus restoration, rejected
  close-queue recovery, predicate-only Menu enablement, nested keyboard/hover/
  typeahead/outside dismissal, palette command/owner teardown, failure
  retention, bounded atomic validation with boolean/integer key separation,
  model identity reconciliation/filter bounds, and empty projection versus
  empty-model state. Ruff and strict mypy pass for the new runtime/tests.
  Next: add the separate staged factory set without changing the twelve-type
  baseline, verify schema-backed configuration and live property binding, add
  real headless-pipeline coverage, then run all repository gates.

### M4k-42b — AVUI/Python choice-surface staged integration (COMPLETE, 1127 CTest / 952 Python tests green; M4/M5 ACTIVE)

- Added `CHOICE_SURFACE_WIDGET_NAMES`, schema-backed registrations, and atomic
  `register_choice_surface_widgets()` for `command-palette`, `menu`, and
  `select`. All factories construct owned keyed-list models and focusable,
  non-container widgets. Conflicts preflight before mutation, and the existing
  twelve-name `BASELINE_WIDGET_NAMES` set is byte-for-byte unchanged.
- `placeholder` and filter-capable `filter` are ordinary config-eligible typed
  properties and pass through the live `WidgetBindingRegistry` adapter path.
  Each registration publishes the already-generated exact widget config
  schema, including the declared model-reference metadata and Menu structure.
- A factory-created Select now mounts, lays out, opens a real owner-bound popup,
  composes exact overlay cells, closes, commits removal, unmounts, and disposes
  through the production `FramePipeline` with the headless backend. Package
  documentation and public exports include the completed staged set.
- The focused file has fourteen cases and passed 25 randomized-hash runs.
  Final gates are green: warning-clean build; all 1127 CTest registrations and
  952 Python tests; repository Ruff; strict mypy over 132 package files;
  generated-schema drift, focused formatting, terminal-boundary,
  unfinished-code, and diff checks. Next: port the staged native Python Dialog
  and its default Button-confirmation service over the same owner-bound modal
  overlay foundation.

### M4k-43a/b — AVUI/Python Dialog runtime and staged confirmation integration (COMPLETE, 1127 CTest / 961 Python tests green; M4/M5 ACTIVE)

- Added native `Dialog` with bounded/sanitized title and text body, an exact-
  JSON action list capped at 32 entries, unique default/cancel roles, ordinary/
  default/cancel close results, default/primary/danger variants, semantic
  command dispatch, failure-preserving actions, opened/closed events, and no
  implicit persistence. Recursive dialog control commands are rejected
  atomically.
- Dialog presentation uses a real owner-bound overlay root and shared focus
  scope. Modal and modeless policies, outside reject/dismiss, default focus,
  Tab wrapping, Enter/Escape, safe prior-focus restoration/fallback, live
  modal/policy/action rebuilds without duplicate opened events, dispatch-time
  deferral, saturation hiding/recovery, and owner teardown all reuse the
  central runtime services.
- The centered panel re-clamps on resize, preserves the always-visible action
  row, wraps at grapheme boundaries, caps body projection at 4096 rows, and
  supports wheel/page/home/end scrolling. A single pre-mount widget subtree
  can replace the text body; it is reparented into a clipping viewport while
  open and restored to the Dialog on normal close. Painting and inspection
  expose all declared title/body/action parts and dialog/button accessibility
  roles.
- Added `DialogConfirmationService`, a bounded 64-request FIFO with one
  unresolved request per Button owner, lifecycle-safe cancellation, serialized
  presentation, contained resolution failures, and true-only-on-default
  resolution. It is injected through the existing `WidgetTreeConfig` service
  seam and attached explicitly; absence still fails Button confirmation
  honestly rather than silently inventing a runtime host.
- Added the separate `DIALOG_WIDGET_NAMES` registration group, preserving the
  twelve-name baseline. The existing generated Dialog schema drives config;
  typed properties use ordinary live binding adapters; a factory-created
  Dialog opens, paints, closes, and removes its actual modal overlay through
  the production headless `FramePipeline`.
- Nine focused groups cover default/cancel/failure/pointer convergence,
  modal/modeless outside policy and live rebuild, constrained resize/scroll,
  widget-body clipping/reparenting plus missing-invoker focus fallback, atomic
  action validation, queue saturation recovery, real Button cancel/accept/
  owner-unmount behavior, staged factory/schema/binding isolation, and the
  real pipeline. All nine passed 25 randomized hash-seed runs. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 961 Python
  tests; repository Ruff; strict mypy over 133 package files; generated-schema
  drift, focused formatting, terminal-boundary, unfinished-code, and diff
  checks. The first broad Python run exposed one unrelated command-stream
  timing flake; it passed immediately in isolation and the required full rerun
  was clean. Next: port the remaining native Python StatusBar/
  NotificationCenter surface.

### M4k-44 — AVUI/Python StatusBar/NotificationCenter runtime and staged integration (COMPLETE, 1127 CTest / 968 Python tests green; M4/M5 ACTIVE)

- Added native `StatusBar` with at most 32 unique ordered fields, atomic exact-
  member normalization, auto/flex/fixed sizing, left/center/right alignment,
  grapheme-safe bounded text, all eight presentation spellings, state-specific
  style parts, non-color markers, accessibility, inspection, and point updates.
- Extended `WidgetTreeConfig` with optional typed `BindingEngine` and
  `ProviderManager` services. `status.refresh` uses the application binding
  graph's transitive reverse lookup, refreshes every upstream provider in
  stable order, contains provider faults, and returns structured accepted/
  skipped/failed accounting.
- Added native `NotificationCenter` as a hidden zero-measure owner of a real
  focus-neutral, children-only overlay. Posting is bounded to 32 visible cards
  and 128 history entries; timed expiry, persistent duration zero, five
  severities, explicit-only assertive live regions, mute policy, `+n more`
  overflow, acknowledgement/dismiss commands and events, policy persistence,
  and queue-rejection rollback match the C++ runtime. Decision-bearing notices
  fail explicitly with a `use Dialog` diagnostic.
- `notifications.open_history` mounts a real modal `Dialog`, updates it from
  live bounded history, restores prior focus on close, and removes its owner-
  bound host safely. Notification overlays never resize the base layout or
  steal focus; policy/active/history/accessibility accounting is inspector-
  visible.
- Added the separate atomic `STATUS_SURFACE_WIDGET_NAMES` registration group
  for `notification-center` and `status-bar`. Existing generated schemas drive
  config, ordinary property adapters prove live binding, baseline names remain
  unchanged, and a factory-created notification reaches the production
  headless `FramePipeline` overlay and commits clean removal.
- Seven focused groups passed all 25 randomized hash seeds. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 968 Python
  tests; 46 nearby widget regressions and 23 config/schema checks; repository
  Ruff; strict mypy over 134 package files; generated-schema drift, focused
  formatting, terminal-boundary, unfinished-code, and diff checks. Next: port
  the native Python Canvas/registered-renderer surface, then continue the
  remaining published staged-widget gaps dependency-first.

### M4k-45 — AVUI/Python Canvas and registered-renderer runtime (COMPLETE, 1127 CTest / 977 Python tests green; M4/M5 ACTIVE)

- Added the typed `CanvasRendererRegistry`, registration/result records, and
  immutable renderer metadata. Stable lowercase names, required paint
  callbacks/origins, semantic roles, ordered unique style parts, UTF-8 bounded
  accessibility text, duplicate origin diagnostics, explicit overrides,
  sorted registry names, and inert unknown lookup mirror the C++ authority.
- Added native `CanvasWidget` with its sole config-eligible/nonserializable
  `renderer` property. Declarative names resolve at mount through the injected
  tree service; missing registries stay unavailable, unknown names enter a
  visible diagnosed error state, overrides remain live, and unmount releases
  service/registration references. Focus and activation remain opt-in.
- Named and in-code renderers share the same metadata validation. In-code
  callbacks and measure functions remain runtime objects, never config or
  persistence. Painting receives only a local-coordinate bounded `Painter`
  plus an immutable size/base-style/declared-part-style context. Strict mode
  raises `PaintError`; production clips and folds drops into frame metrics;
  callback exceptions continue to the separately specified future error
  boundary.
- Inspection exposes renderer source/origin/error, measure presence, style
  parts, presentation state, and accessible role/name/value. The separate
  atomic `CANVAS_WIDGET_NAMES` factory group reuses the published Canvas
  schema, proves config and ordinary live binding, leaves the twelve-name
  baseline unchanged, and renders a factory-equivalent named renderer through
  the real headless frame pipeline.
- Nine focused groups passed all 25 randomized hash seeds. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 977 Python
  tests; repository Ruff; strict mypy over 135 package files; generated-schema
  drift, terminal-boundary/unfinished-code, and diff checks. Next: audit and
  port the executable custom-widget registration/inert-catalog path from
  M5b-7, then continue the remaining published Python staged-widget gaps
  dependency-first.

### M4k-46 — AVUI/Python live custom-registry declarative bridge (COMPLETE, 1127 CTest / 978 Python tests green; M4/M5 ACTIVE)

- Audited the already complete bounded Python registration envelope and inert
  metadata catalog against C++ M5b-7. The missing seam was exact projection:
  declarative callers could only duplicate an executable registration into a
  second metadata record by hand.
- `config.declarative_catalog` now accepts either the existing inert metadata
  iterable or a live typed `WidgetRegistry`. Live snapshots enumerate exact
  sorted membership and copy only stable declarative metadata—name, schema
  document, child-container/focus flags, and named slots. Factory/callback
  members are neither read nor invoked, so stages 6–10 remain off-terminal and
  side-effect free.
- The idiomatic `@register` custom-widget path is covered end-to-end with the
  shared sparkline schema and capability declarations. Tests prove profile-
  independent validation, focus and slot planning, schema default material-
  ization, zero factory calls through planning, explicit config-aware factory
  construction, live property assignment, and declarative rejection of a
  registered type whose schema document is intentionally null.
- Capability declaration evaluation/fallback dispatch remains gated because
  file 05 defines no capability-name mapping API. Snapshot migration (file
  13), error boundaries (file 14), worker qualified-name policy (file 11), and
  the formal custom conformance harness (file 15) remain outside this locally
  specified bridge.
- The focused custom bridge passed all 25 randomized hash seeds. Final gates
  are green: the unchanged warning-clean C++ build and all 1127 CTests; all 978
  Python tests; repository Ruff; strict mypy over 135 package files; generated-
  schema drift and diff checks. Next: port the native Python Flex/Grid widget
  wrappers and their separate staged factory/config/binding/headless-pipeline
  integration over the already complete layout policies (M5c-1).

### M4k-47 — AVUI/Python native Flex/Grid runtime and staged integration (COMPLETE, 1127 CTest / 985 Python tests green; M4/M5 ACTIVE)

- Added native `Flex` and `Grid` widget wrappers over the already complete
  integer-only policies. Both preserve the C++ type/style identities, delegate
  measure/arrange through the Widget layout-node seam, and paint children
  through the shared content-rect clip chain with dropped-write accounting.
- Flex exposes live config-eligible `axis`, `gap`, `justify`, `align_items`, and
  whole-array `items` properties. Canonical item records materialize defaults,
  reject unknown members, enforce the published 4096-entry and 10000-weight
  bounds, keep `auto` exclusive to per-child alignment, and synchronize direct
  typed setters with ordinary property observers and invalidation classes.
- Grid exposes live config-eligible `rows`, `columns`, `row_gap`, `column_gap`,
  and whole-array `placements` properties. Integer config tracks canonicalize
  to `cells(N)` while canonical unit spellings retain exact `Length` behavior;
  declarations enforce 4096 tracks/placements, signed non-negative gaps,
  required row/column fields, positive spans, and bounded `start + span`.
- Added the separate atomic `FLEX_GRID_WIDGET_NAMES` factory group with exact
  published schemas, child-container/focus metadata, and ordinary property-
  adapter binding. The twelve-name baseline remains unchanged. A real factory-
  created Grid/Flex/Label tree now mounts, lays out, paints, and commits through
  the headless frame pipeline with exact geometry and canvas output.
- Seven focused groups passed all 25 randomized hash seeds. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 985 Python
  tests; 65 nearby layout/widget/config regressions; repository Ruff; strict
  mypy over 135 package files; generated-schema drift, unfinished-code, and
  diff checks. Next: port the native Python themed Frame/panel widget and its
  exact-one-child declarative/factory/binding/headless integration (M5c-2).

### M4k-48 — AVUI/Python themed Frame/panel runtime and staged integration (COMPLETE, 1127 CTest / 990 Python tests green; M4/M5 ACTIVE)

- Added native `Frame` over the complete `FrameLayout` policy with the C++
  `Frame` type/style identity, one-child runtime layout invariant, default
  one-cell border, live uniform padding projection, and clipped content paint.
  The published declarative schema still requires exactly one child while an
  empty runtime Frame remains valid for border-only/collapse presentation.
- Added config-eligible/nonserializable `title`, `footer`, and `padding`
  properties with ordinary observers and measurement invalidation. Decoration
  text is bounded by 4096 UTF-8 bytes, padding by `[0, 4096]`, captions use only
  the first logical line, and grapheme/cell-safe end ellipsis preserves the
  border footprint. Direct typed setters and property/binding writes converge.
- Frame owns the required collapsed-paint override: a content-collapse keeps
  the border shell, while a `1x1` bordered frame renders the documented middle
  dot. Normal frames expose `border`, `title`, and `footer` semantic style
  parts and select ASCII or themed Unicode glyphs through the mounted style
  engine without introducing terminal dependencies.
- Added the separate atomic `FRAME_WIDGET_NAMES` registration with the exact
  schema, child-container/focus metadata, and factory/config/binding proof; the
  twelve-name baseline remains unchanged. A factory-created Frame/Label tree
  uses a compiled light-glyph theme and commits exact Unicode border/caption/
  content output through the real headless frame pipeline.
- Five focused groups passed all 25 randomized hash seeds. Final gates are
  green: all 1127 CTest registrations and 990 Python tests; 85 nearby layout,
  style, widget, and config regressions; repository Ruff; strict mypy over 135
  package files; generated-schema drift, unfinished-code, and diff checks.
  Next: completed as M4k-49 below.

### M4k-49 — AVUI/Python Tabs/ViewStack runtime and staged integration (COMPLETE, 1127 CTest / 996 Python tests green; M4/M5 ACTIVE)

- Added native `Tabs` over the complete `ViewStackLayout` policy with the C++
  `Tabs` type/style identity. Exactly one effective page receives measurement,
  full content geometry, and clipped painting; inactive pages remain mounted
  but become `HIDDEN` and zero-arranged, excluding them from traversal, cursor
  ownership, painting, and hit testing without losing widget-local state.
- Added the bounded config-eligible/nonserializable `active_index` property,
  exact `[0, 4095]` and current-child validation, effective empty/preassembly
  clamping, direct setter, and wrapping next/previous helpers. Child assembly,
  creation, and defensive frame-boundary synchronization project visibility
  before normal layout while preserving a preselected index during assembly.
- Activation is atomic across focus eligibility: the incoming page is revealed
  before focus moves, the outgoing focused descendant is remembered by stable
  page/widget ID, a still-eligible remembered target or first eligible target
  is requested, and only then are all other pages hidden. Inactive ScrollView
  offsets and ListView selection remain intact through repeated switches.
- Added the separate atomic `TABS_WIDGET_NAMES` registration with the exact
  existing schema, child-container/focus metadata, configuration and live
  property-adapter proof; the twelve-name baseline remains unchanged. A
  factory-created Tabs/Label tree commits the exact `SECOND` then `FIRST`
  transition through the real headless pipeline without inactive content
  leaking into either frame.
- Six focused groups passed all 25 randomized hash seeds. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 996 Python
  tests; 174 nearby layout/widget/focus/event/config regressions; owned Python/
  script Ruff; strict mypy over 135 package files; generated-schema drift,
  unfinished-code, terminal-boundary, and diff checks. Whole-tree Ruff remains
  intentionally unmodified because it reports eight pre-existing warnings in
  the vendored `confy` submodule. Next: completed as M4k-50 below.

### M4k-50 — AVUI/Python SplitPane runtime and staged integration (COMPLETE, 1127 CTest / 1002 Python tests green; M4/M5 ACTIVE)

- Added native `SplitPane` over the complete `SplitPaneLayout` policy with the
  C++ `SplitPane` type/style identity, the exact two-region runtime minimum,
  horizontal/vertical allocation, one-cell divider geometry, clipped child
  painting, and `divider` semantic style part. ASCII or mounted-theme glyphs
  render the correct vertical/horizontal divider without terminal coupling.
- Added bounded config-eligible/nonserializable `axis`, `weights`, and `minima`
  properties with exact 4096-entry and `[1, 1000000]` element limits, direct
  typed setters, live ordinary binding observers, and full inspect output for
  configuration, arranged extents, and divider geometry. The `weights` array
  is declared separately for snapshot persistence as required by AVUI-WID-006.
- Divider resizing delegates minimum-constrained integer math to the shared
  policy, then atomically publishes the exact resulting extent ratios through
  the live weights property. Mounted pointer handlers use normal EventRouter
  press capture, keep resizing outside the widget, release on mouse-up, and
  remove handlers/capture safely on unmount or disposal; axis changes cancel
  an active resize operation.
- Added the separate atomic `SPLIT_WIDGET_NAMES` registration with the exact
  existing schema, child-container/focus metadata, configuration and binding
  proof; the twelve-name baseline remains unchanged. A factory-created
  SplitPane/Label tree commits an exact light-glyph frame at equal `8:8`
  extents, resizes to persistent `11:5` weights, and commits the second frame
  through the real headless pipeline.
- Six focused groups passed all 25 randomized hash seeds. Final gates are
  green: warning-clean build; all 1127 CTest registrations and 1002 Python
  tests; 151 nearby layout/widget/event/config regressions; owned Python/script
  Ruff; strict mypy over 135 package files; generated-schema drift, unfinished-
  code, terminal-boundary, and diff checks. The whole-tree vendored Ruff note
  from M4k-49 is unchanged. Next: audit the remaining locally specified Python
  surfaces against the backlog and implement the next dependency-complete gap;
  keep missing-file persistence/control formats and direct VT/Windows behind
  their existing gates.

### M4k-51 — AVUI/Python control-object address codec parity (COMPLETE, 1127 CTest / 1024 Python tests green; M4/M5 ACTIVE)

- Added the reusable native Python Schema 3.1 address value/codec surface:
  typed failure reasons, exact-once UTF-8 segment encoding with uppercase
  percent hex, exact-once decoding with lowercase acceptance, canonical
  decode/re-encode comparison, parsed decoded identity, and nonthrowing
  validation. The complete Table 3.10 class/chain matrix is enforced, including
  the mandatory view/overlay parent for widgets and rejection of repeated,
  unknown, dangling, or overlong class chains (AVUI-CTL-003/004/007).
- The decoder preserves the normative no-double-encoding rule: a remaining
  percent sequence after one decode is literal ID data. During parity work, an
  existing C++ edge defect was found: `%2E` and `%2e%2E` decoded to the reserved
  IDs `.` and `..` but were accepted because the check ran before decoding.
  Both realizations now reject decoded reserved IDs while `%252E` still
  correctly denotes the literal ID `%2E` (AVUI-CTL-004).
- The codec is exported from `avui.core` as the shared dependency for named
  selection sets and future addressable-object surfaces; selection code no
  longer needs to invent a partial parser or trust resolver-produced strings.
  Twenty-two Python checks and the thirteen native address registrations cover
  adversarial Unicode/percent round trips, malformed and non-UTF-8 input,
  reserved IDs, canonical equivalence, every valid/invalid chain row, parsed
  identities, typed errors, and runtime type boundaries.
- Final gates are green: warning-clean incremental native build; all 1127 CTest
  registrations and 1024 Python tests; owned Python/script Ruff; strict mypy
  over 136 package files; generated-schema drift, unfinished-code, and diff
  checks. Next: completed as M4k-52 below.

### M4k-52 — AVUI/Python named live/frozen selection sets (COMPLETE, 1127 CTest / 1034 Python tests green; M4/M5 ACTIVE)

- Added native `tags.SelectionManager` and immutable-identity
  `tags.SelectionSet` objects over the existing Application, tag index,
  predicate, clock, and address foundations. One manager may claim an
  Application at a time; explicit close/context ownership and a finalizer
  release the claim safely. Full creation keeps Schema 9.1's distinct ID/name,
  convenience `live`/`freeze` use the authored name as ID, and duplicate ID or
  name errors identify both claimants (AVUI-TAG-016, AVUI-DOM-006).
- Creation compiles exclusively through the bounded widget-targeting selector
  surface, records normalized query/provenance plus Application sequence and
  monotonic timestamp, and publishes a canonical
  `avui://app/{app}/selection/{set}` address. Every resolved member address is
  parsed and canonicalized through M4k-51, then required to identify the exact
  stable widget ID in the same Application; bad, cross-Application, or wrong-
  class resolver output cannot partially insert a set (AVUI-TAG-016,
  AVUI-CTL-003/004/007).
- Frozen sets retain captured immutable member records and their original
  index generation/revision zero forever; later unmounts partition exact
  matched/dangling stats without erasing the stable IDs, addresses, reasons, or
  ranks. Live index-only sets resolve lazily at most once per index generation,
  while pseudo-state selectors re-evaluate on every observation. Identity-set
  changes bump revision once; irrelevant generation changes, provenance-only
  changes, repeat observation, and same-ID document reordering do not
  (AVUI-TAG-017, AVUI-DOM-007/008).
- Members are immutable and remain in global preorder with bounded uint32
  ranks and deterministic deduplicated positive-atom reasons; purely negative
  matches retain the normalized expression reason. The latest immutable query
  plan stays inspectable. `to_json()` emits exactly the twelve-field
  `avui.selection/v1` document, including bounded creation/revision/generation,
  all member records, reasons, and current stats, so future devtools/control
  consumers do not need an alternate representation (AVUI-TAG-015/018).
- Ten conformance groups cover exact schema/stamps/addressing, frozen dangling
  behavior, live membership/revision accounting, rank-only reorder, reasons
  and pseudo-state refresh, duplicate claimants/lookups/removal, sole-registry
  ownership, invalid query/identity/resolver isolation, one-pass encoded IDs,
  and a real WidgetTree mount/unmount path. All pass under 25 hash seeds; 35
  nearby tag/Application tests pass. Final gates are green: warning-clean
  build; all 1127 CTest registrations and 1034 Python tests; owned Ruff; strict
  mypy over 137 package files; generated-schema drift, unfinished-code,
  terminal-boundary, and diff checks. Next: completed as M4k-53 below.

### M4k-53 — AVUI/Python uniform group results and total state operations (COMPLETE, 1127 CTest / 1044 Python tests green; M4/M5 ACTIVE)

- Added native `tags.GroupOperations` for either ephemeral widget-targeting
  query strings or named `SelectionSet` objects. Each invocation resolves and
  copies stable widget IDs, canonical addresses, uint32 document ranks, and
  optional selection provenance before mutation begins, preserving original
  document order even when an early target changes the predicate that selected
  later targets (AVUI-TAG-019, AVUI-DOM-007/008).
- Added immutable `GroupResult`/`GroupTargetRecord` values with exact
  `requested`/`applied`/`skipped`/`failed` accounting, one ordered record per
  requested target, stable status/code/message fields, a full-accounting
  predicate, and deterministic five-field JSON projection. Frozen dangling
  IDs skip as `tag.group.target_unmounted`; stable-ID/address disagreement
  fails as `tag.group.address_mismatch`; any thrown target mutation fails only
  that member as `tag.group.target_error`, and all later targets continue
  (AVUI-TAG-019).
- Implemented the complete Table 9.8 total state rows for both target forms:
  typed `set_visibility` plus `show`/`hide`/`collapse`, and typed
  `set_enablement` plus `enable`/`disable`. Successful already-equal values
  count as applied because the requested final state is established. All calls
  delegate to the ordinary widget setters, retaining layout/style
  invalidation, visibility hooks, pseudo-state projection, and deterministic
  focus relocation when a focused target becomes hidden, collapsed, or
  disabled.
- Request-wide enum/query validation happens before resolution/mutation;
  ephemeral queries require the WidgetTree's transactional TagIndex and use
  the same bounded widget-targeting compiler. Local imperative/declarative
  application authority needs no capability check. External-agent grants and
  envelopes remain exclusively owned by missing file 10 and are not guessed
  in this engine.
- Eight conformance groups (ten pytest cases) cover frozen dangling accounting
  and exact JSON, query aliases/document snapshots/idempotence, same-generation
  live pseudo-state refresh, real FocusManager relocation, per-target address
  mismatch, thrown-target continuation, request preflight, and missing-index/
  target-type errors. All pass under 25 hash seeds; 53 nearby tag/selection/
  focus/widget tests pass. Final gates are green: warning-clean build; all 1127
  CTest registrations and 1044 Python tests; owned Ruff; strict mypy over 138
  package files; generated-schema drift, unfinished-code, terminal-boundary,
  and diff checks. Next: completed as M4k-54 below.

### M4k-54 — AVUI/Python heterogeneous atomic group property assignment (COMPLETE, 1127 CTest / 1047 Python tests green; M4/M5 ACTIVE)

- Added `GroupOperations.set_property` for both ephemeral query strings and
  named `SelectionSet` targets, reusing M4k-53's stable document-order target
  snapshot and exact result-accounting engine. Property-name validation is
  request-wide and precedes query resolution or mutation; an absent declaration
  is a target-local `tag.group.property_missing` skip rather than a batch
  failure (AVUI-TAG-019/020).
- Each mounted target looks up its own erased reactive property declaration and
  independently decodes, type-checks, normalizes, compares, notifies, and
  invalidates through the existing `Property.assign_json` primitive. This
  deliberately imposes no global type homogeneity. `PropertyError` becomes
  `tag.group.property_invalid`, bounded observer-cycle/depth refusal becomes
  `tag.group.property_rejected`, and other observer/target exceptions use the
  engine's isolated `tag.group.target_error`; failed targets retain their old
  value and later targets continue.
- Changed and already-equal assignments both count as applied, with distinct
  messages, because the requested final state is established. Runtime group
  assignment intentionally bypasses the separate `config_eligible` policy,
  matching the native implementation and AVUI-STA-003. The JSON-compatible
  request is defensively copied once and again per target so a custom decoder
  cannot mutate caller data or influence a later heterogeneous target. Lazy
  property imports preserve the existing tags/widget initialization boundary.
- Three added pytest cases cover heterogeneous string/numeric/missing targets,
  config-ineligible runtime mutation, target-specific normalization failure,
  frozen-selection assignment, observer-exception rollback and continuation,
  idempotent unchanged reporting, real reentrancy rejection, and empty-name
  preflight. The 13 group-operation cases pass under 25 hash seeds; 64 nearby
  tag/selection/property/widget/focus tests pass. Final gates are green:
  warning-clean native build; all 1127 CTest registrations and 1047 Python
  tests; owned Ruff; strict mypy over 138 package files; generated-schema
  drift, unfinished-code, terminal-boundary, and diff checks. Next: completed
  as M4k-55 below.

### M4k-55 — AVUI/Python focus-first-eligible group operation (COMPLETE, 1127 CTest / 1050 Python tests green; M4/M5 ACTIVE)

- Added `GroupOperations.focus_first_eligible` for both ephemeral query and
  named `SelectionSet` targets. Resolution still snapshots all stable IDs,
  addresses, ranks, and original document order before focus changes; the
  first eligible member is chosen in that order rather than traversal/
  `tab_index` order, exactly expressing Table 9.8's group intent
  (AVUI-TAG-019/021).
- The operation requires a FocusManager with an active rooted scope, then
  delegates every candidate to the central `FocusManager.eligible` predicate:
  mounted, effectively visible through ancestors, enabled, available, inside
  the active scope, and focusable. Ineligible members skip as
  `tag.group.focus_ineligible`; after the first eligible member is selected,
  later live members skip as `tag.group.focus_not_selected`, while the shared
  engine retains its dangling/address-mismatch accounting.
- Focus delivery uses the ordinary cancellable `focus.request` path and the
  stable reason `tag-group-focus-first-eligible`. A veto fails that selected
  target as `tag.group.focus_rejected`, leaves prior focus intact, and does not
  fall through to another member. When no eligible member exists—including an
  empty query—the operation leaves focus unchanged and emits exactly
  `tag.group.no_eligible_focus` through WidgetTree diagnostics. A veto is not a
  no-eligible case and emits no such diagnostic (AVUI-FOC-001/002/006).
- Three conformance tests cover outside-scope, ancestor-hidden, disabled,
  unavailable, and nonfocusable members; document order overriding opposing
  tab indices; exact per-target statuses/counts; frozen-selection no-match;
  empty-query diagnosis; missing-scope preflight; and cancellable focus veto.
  All 16 group-operation cases pass under 25 hash seeds; 66 nearby tag/
  selection/widget/focus/router tests pass. Final gates are green:
  warning-clean native build; all 1127 CTest registrations and 1050 Python
  tests; owned Ruff; strict mypy over 138 package files; generated-schema
  drift, unfinished-code, terminal-boundary, and diff checks. Next: completed
  as M4k-56 below.

### M4k-56 — AVUI/Python provenance-safe group style-class operations (COMPLETE, 1127 CTest / 1052 Python tests green; M4/M5 ACTIVE)

- Added `GroupOperations.apply_style_class` and `remove_style_class` for query
  and named-selection targets. Both parse/normalize once with the `group style
  class` source context and validate `code` assignment authority before target
  resolution or mutation, so malformed and framework-reserved tags reject the
  whole request without partial effects (style-class portion of
  AVUI-TAG-019/023).
- Application delegates to ordinary `Widget.assign_tag`, recording exactly
  `Provenance.CODE`; removal delegates to `Widget.unassign_tag` for that same
  authority, so theme/config/plugin assignments of the normalized tag survive.
  Each real mutation updates the mounted TagIndex and bumps its generation in
  the same call, clears the affected StyleEngine subtree cache, and marks STYLE
  invalidation. Repeat apply/remove is deliberately counted as applied while
  changing neither index generation nor style invalidation accounting.
- The shared tag-assignment validator remains the single policy owner for
  grammar, reserved namespaces, and any future registered derived names. The
  optional AVUI-TAG-006 derived-tag capability is not exposed by either current
  realization, so no derived name can presently be registered or accidentally
  accepted through a separate group-only policy.
- Two conformance tests cover whitespace/case normalization, query and frozen-
  selection targets, coexisting theme/code provenance, exact index-generation
  deltas, idempotence, cache invalidation, immediate live resolved-color
  changes, authority-scoped removal, and whole-request invalid-tag rejection.
  All 18 group-operation cases pass under 25 hash seeds; 69 nearby tag/
  selection/widget/style tests pass. Final gates are green: warning-clean
  native build; all 1127 CTest registrations and 1052 Python tests; owned Ruff;
  strict mypy over 138 package files; generated-schema drift, unfinished-code,
  terminal-boundary, and diff checks. Next: completed as M4k-57 below.

### M4k-57 — AVUI/Python local group command invocation (COMPLETE locally, AVUI-TAG-022 external-capability clause gated; 1127 CTest / 1054 Python tests green; M4/M5 ACTIVE)

- Added `GroupOperations.invoke_command` for ephemeral query and named-
  selection targets, reusing the stable document-order snapshot and isolated
  result engine. A command registry is required, command names must be
  nonempty, and the registry's canonical alias/exact-JSON/schema validator
  preflights the entire request before any handler or command event can run
  (local-authority portion of AVUI-TAG-019/022).
- Every live member receives a fresh `CommandContext` with its exact Widget,
  decoded view ID, active focus-scope ID, copied arguments, and immutable group
  metadata: canonical target address, original uint32 document rank, and
  optional selection address. Query targets carry the same current document
  rank but no selection provenance. Handler selection and enablement remain
  centralized in `CommandRegistry`, including alias resolution and tier/scope
  precedence; disabled targets skip without executing a handler or emitting
  invocation events.
- Completed and pending invocations count as applied, with pending correlation
  retained by the registry. Disabled targets map to
  `tag.group.command_disabled`; cancelled, failed/throwing, unavailable, and
  invalid-status outcomes map to their exact failed records. Registry
  exception containment and group target isolation ensure one faulty handler
  cannot prevent later members from running. This surface deliberately grants
  only local application authority; the external scoped-capability envelope
  remains owned by missing spec file 10 and is not inferred here.
- Two conformance tests cover completed, disabled, throwing, and pending
  handlers in one frozen selection; exact target/view/active-scope/member/args
  context; query provenance; pending tracking; nonexecuting enablement; and
  request-wide invalid-argument, unknown-command, empty-name, and missing-
  registry failures with zero handler/event effects. All 20 group-operation
  cases pass under 25 hash seeds; 83 nearby tag/selection/command/focus/style/
  widget tests pass. Final gates are green: warning-clean native build; all
  1127 CTest registrations and 1054 Python tests; owned Ruff; strict mypy over
  138 package files; generated-schema drift, unfinished-code, terminal-
  boundary, and diff checks. Next: completed as M4k-58 below.

### M4k-58 — AVUI/Python local group provider refresh (COMPLETE locally, external provider-execution capability gated; 1127 CTest / 1057 Python tests green; M4/M5 ACTIVE)

- Added `GroupOperations.refresh_providers` for ephemeral query and named-
  selection targets over the same stable snapshot/accounting engine. The
  WidgetTree must provide both its application-owned `BindingEngine` and
  `ProviderManager`; missing services fail request-wide before any target
  refresh starts (Table 9.8 refresh-providers row / AVUI-TAG-019).
- Each live widget resolves upstream provider IDs through the binding graph's
  existing direction- and path-aware transitive reverse traversal. Disabled
  bindings are ignored, provider IDs are stable/sorted, and widgets with no
  upstream provider skip as `tag.group.provider_missing`. Provider refresh is
  delegated to `ProviderManager.request_refresh`, preserving CREATED/STOPPED
  startup/restart, failure/retry scheduling, command-provider overlap policy,
  application-scope shutdown, and push/nonrefreshable rejection semantics.
- A request-local provider-result cache guarantees that one provider feeding
  multiple selected widgets is refreshed only once while every widget still
  receives its own complete record. Multi-provider results concatenate stable
  `id: message` diagnostics; any failed provider makes the target
  `tag.group.provider_refresh_failed`, otherwise any accepted provider makes it
  applied, and an all-skipped set becomes `tag.group.provider_refresh_skipped`.
  Provider exceptions are contained and cached as failed results so later
  targets continue deterministically.
- Three conformance tests cover query and frozen-selection forms; real pull
  startup/restart and failed polling; unsupported push providers; a transitive
  provider→model→widget path; shared-provider deduplication per request;
  missing bindings/services; accepted-plus-skipped, all-skipped, mixed-failure,
  and thrown-refresh aggregation; stable ordering/messages; and exact target
  counts/codes. All 23 group-operation cases pass under 25 hash seeds; 94
  nearby tag/selection/provider/binding/status-surface tests pass. Final gates
  are green: warning-clean native build; all 1127 CTest registrations and 1057
  Python tests; owned Ruff; strict mypy over 138 package files; generated-
  schema drift, unfinished-code, terminal-boundary, and diff checks. This API
  is local application authority; external provider-execution capabilities
  remain owned by missing spec file 10. Next: completed as M4k-59 below.

### M4k-59 — AVUI/Python shared selector-consumer and legacy-mapping parity (COMPLETE, 1127 CTest / 1058 Python tests green; M4/M5 ACTIVE)

- Added `python/tests/test_tags_consumer_parity.py`, which consumes the exact
  committed `cpp/tests/tags/data/consumer_parity.jsonl` corpus and drives every
  case through direct `Matcher` execution, indexed `TagIndex` diagnostics/
  devtools queries, the style-selector adapter, and event-channel combined
  selectors. All four consumers must return identical membership in stable
  document order and identical diagnostic code/severity sequences.
- The production-path audit confirms style selectors delegate to
  `compile_query`, channels delegate to `compile_combined` while retaining
  successful warnings, and the index executes the same immutable `Matcher`;
  there is no private consumer grammar. The 12 corpus cases cover registered
  and unknown types, compact notation, state clauses, and both warning and
  error diagnostics.
- AVUI-TAG-025 remains normatively mapped by Table 9.10. A production-source
  audit found no legacy `get_win_by_tag`, immediate-printing, panel show/hide/
  move, or window-title APIs, so the optional compatibility shim is
  intentionally absent. Its migration-fixture method remains gated on missing
  file 15. AVUI-TAG-026 telemetry mechanics remain gated on missing files
  10/13 and were not inferred.
- The new cross-consumer test passes under 25 hash seeds; 71 nearby selector,
  style, channel, selection, and group-operation tests pass. Final gates are
  green: warning-clean native build; all 1127 CTest registrations and 1058
  Python tests; owned Ruff; strict mypy over 138 package files; generated-
  schema drift, unfinished-code, terminal-boundary, legacy-API absence, and
  diff checks. Next: completed as M4k-60 below.

### M4k-60 — AVUI/Python bounded raw VT input normalizer (COMPLETE foundation, AVUI-BCK-014 remains ACTIVE; 1127 CTest / 1097 Python tests green; M4 ACTIVE)

- Added the backend-neutral `avui.input.InputNormalizer`, `NormalizerConfig`,
  and immutable `NormalizeResult`. Raw bytes are decoded incrementally into
  Schema 5.3 events with the same stable key names and application-owned
  `EventEmitter` sequence/clock domain as the native implementation
  (AVUI-EVT-004/005; prerequisite for AVUI-BCK-014).
- The normalizer covers split UTF-8 and grapheme-safe text, named C0 controls,
  CSI/SS3 keys and xterm modifiers, Kitty keyboard text/function/modifier/
  repeat forms, late XTVERSION suppression, deterministic ESC-versus-Alt
  timing, atomic bracketed paste, SGR 1006 and X10 mouse, motion coalescing,
  and EOF-to-shutdown intent. Paste payloads and incomplete sequences are
  independently bounded; invalid UTF-8, C1 controls, release-only Kitty
  events, unknown sequences, and overlong hostile input are dropped without
  leaking terminal bytes into public events.
- The module imports no terminal API and performs no I/O, so both the direct
  byte-stream backend and Windows VT tier can reuse it without weakening the
  backend boundary. Its paste terminator remains correct even when split
  across reads, a stricter incremental case than the original native unit
  corpus.
- All 39 normalizer cases pass under 25 hash seeds; 80 nearby keymap, curses,
  event-router, and runtime-session tests pass. Final gates are green:
  warning-clean native build; all 1127 CTest registrations and 1097 Python
  tests; owned Ruff; strict mypy over 139 package files; generated-schema,
  unfinished-code, terminal-boundary, and diff checks. Next: implement the
  transport-independent direct ANSI/VT transaction backend over this
  normalizer, completed as M4k-61 below.

### M4k-61 — AVUI/Python transport-independent direct ANSI/VT Backend (COMPLETE core, AVUI-BCK-014 remains ACTIVE; 1127 CTest / 1114 Python tests green; M4 ACTIVE)

- Added exported `AnsiVtBackend`, `AnsiVtConfig`, `ReadStatus`/`ReadResult`,
  and the backend-scoped `TerminalTransport` protocol. Construction is inert
  and exposes a bounded initial size for pipeline assembly; initialization is
  the only acquisition point, validates discovered cursor addressing and
  dimensions, refuses `TERM=dumb`, enters alternate-screen/autowrap/cursor
  state atomically, and rolls partial startup back without exposing transport
  exception text (AVUI-BCK-004/010/013/014).
- Shutdown is idempotent and restores alternate screen, paste/focus/mouse/
  Kitty/synchronized-output/autowrap/SGR state, then canonical input, cursor
  visibility, and finally transport ownership in fixed order. Failed cleanup
  receives one bounded repair attempt and is counted rather than leaking raw
  control bytes into diagnostics.
- The differential transaction encoder uses absolute cursor moves per run,
  clips clear/run output, validates complete wide-cell footprints and scalar
  UTF-8 before any commit, applies the shared color degradation ladder and
  advertised attributes, encodes all cursor shapes, bounds and sanitizes
  title/OSC-8 payloads, and wraps commits in synchronized output only when
  advertised. Transaction overflow and transport would-block are recoverable,
  request full damage, never increment successful commits, and escalate after
  the configured consecutive-failure bound.
- Runtime input reuses M4k-60's single `InputNormalizer`, negotiates paste,
  focus, SGR/X10 mouse, and Kitty modes against the immutable profile, bounds
  event queues, translates EOF into lifecycle shutdown intent, and coalesces
  resize notifications until the 120 ms settle point before atomically
  replacing profile dimensions, prioritizing `view.resized`, and requesting a
  full repaint. `RuntimeSession` drives the backend through a real first frame,
  normalized input, shutdown, and ordered restoration.
- All 17 backend cases plus 39 normalizer cases pass under 25 hash seeds; 119
  nearby backend/render/runtime tests pass. Final gates are green: warning-
  clean native build; all 1127 CTest registrations and 1114 Python tests;
  owned Ruff; strict mypy over 140 package files; generated-schema, unfinished-
  code, terminal-boundary, and diff checks. Next: implement the native POSIX
  direct terminal transport with defensive capability discovery/probe/cache,
  real PTY conformance, signal-safe resize, and event-loop-native wake; then
  add the Windows VT and legacy tier transports/selector to close
  AVUI-BCK-014.

### M4k-62 — AVUI/Python native POSIX direct terminal transport and discovery (COMPLETE POSIX realization, AVUI-BCK-014 remains ACTIVE for Windows; 1127 CTest / 1131 Python tests green; M4 ACTIVE)

- Added exported backend-neutral `TerminfoHints`, `ActiveProbeResults`, and
  `DiscoveryOptions` records plus deterministic layered discovery matching
  the native realization: conservative base, bundled known-terminal database,
  typed terminfo observations, environment hints, optional live/cached probe
  evidence, hard `TERM=dumb` degradation, and final explicit color override.
  Unknown terminals remain interactive with conservative capabilities rather
  than failing or hanging, and the immutable `avui.caps/v1` profile records
  sources in normative order (AVUI-BCK-006/007/010/014).
- Added the bounded active-probe engine for DA1, XTVERSION, UTF-8 width via two
  `CSI 6n` replies, and Kitty keyboard enhancement. It consumes only exact,
  bounded replies, preserves unrelated user input byte-for-byte for the shared
  normalizer, fails safely on probe EOF, and uses one short monotonic timeout.
  The optional per-TERM JSON cache is capped at 64 KiB/64 entries, validates
  owner/type/mode/no-follow constraints, rejects hostile documents, and writes
  through a private exclusive temporary file plus fsync/atomic replacement.
- Added the inert production POSIX transport and public POSIX factories. The
  transport requires terminal input/output, excludes duplicate acquisition of
  one physical terminal, enters eight-bit noncanonical/no-echo/no-signal raw
  mode with nonblocking input, reports dimensions through the terminal API,
  retries interrupts, distinguishes would-block/EOF/fatal I/O, completes
  partial output writes, and restores the exact saved termios and descriptor
  flags idempotently. Native descriptors and terminal constants remain behind
  the backend-scoped seam (AVUI-BCK-004/005/013/014).
- POSIX resize ownership uses a nonblocking close-on-exec self-pipe. The
  installed SIGWINCH handler only writes one byte to each registered physical
  terminal, resize storms drain/coalesce before the existing 120 ms settle,
  and the prior handler is restored after the last owner. Synchronous waits
  poll input plus resize; `wait_for_event_async()` now registers those sources
  directly with the asyncio loop and always removes readers/timers on wake or
  cancellation, avoiding UI-writer polling (AVUI-BCK-011; AVUI-RUN-012).
- All 17 direct-backend, 8 discovery/probe/cache, and 9 real-PTY POSIX cases
  pass under 25 hash seeds; 136 nearby backend/input/render/runtime tests pass.
  Test fixtures now declare their intended non-dumb terminal instead of
  inheriting the runner's `TERM`, and the existing command-stream firehose
  check waits for its exact 1,200-record completion counter rather than racing
  the first delivered batch; both variants pass under 25 hash seeds.
  Final gates are green: warning-clean native build; all 1127 CTest
  registrations and 1131 Python tests; owned Ruff; strict mypy over 143
  package files; generated-schema, unfinished-code, terminal-boundary, and
  diff checks. Next: implement the Python Windows VT-mode adapter, Console
  input translation/resize, hosted ConPTY surface, semantic legacy Console
  fallback, and typed tier selector to close AVUI-BCK-014.

### M4k-63 — AVUI/Python platform-neutral Windows Console input translation (COMPLETE dependency, AVUI-BCK-014 remains ACTIVE; 1127 CTest / 1144 Python tests green; M4 ACTIVE)

- Added the internal, platform-neutral `WindowsInputTranslator` and closed
  typed facts for Console keys, modifiers, mouse buttons, and mouse record
  kinds. Native Win32 constants/records can now stop at one backend-scoped
  adapter while both the preferred VT and legacy tiers reuse the existing
  `InputNormalizer` byte-stream boundary (AVUI-BCK-004/009/014;
  AVUI-EVT-004/005).
- Translation matches the completed C++ Windows tier: Unicode BMP input,
  surrogate pairs and malformed UTF-16 replacement; Alt versus AltGr;
  key-up/zero-repeat filtering; named navigation and F1-F24 sequences;
  modified functional keys; Ctrl+Space; SGR mouse press/release/motion/wheel
  with window-relative coordinates; mode-gated focus records; and sticky
  resize notification. Input is capped at 64 KiB, sequences are retained or
  dropped atomically, reads are bounded, and the saturating dropped-byte
  counter exposes pressure without unbounded buffering.
- The native and normative event audit confirmed that terminal focus reports
  deliberately have no Schema 5.3 public input event: they are dropped at the
  raw-normalization boundary and never confused with application
  `FocusManager` events. The end-to-end translator/normalizer test proves
  Unicode, modified keys, pointer facts, and that focus escape bytes do not
  leak as text or key input.
- All 13 translator cases pass under 25 hash seeds; 69 nearby input/direct-VT
  tests pass. Final gates are green: warning-clean native build; all 1127
  CTest registrations and 1144 Python tests; repository Ruff; strict mypy
  over 144 package files; generated-schema, unfinished-code, terminal-
  boundary, and diff checks. Next: add the native Win32 Console acquisition
  seam and preferred direct VT transport, then the typed tier selector,
  semantic legacy backend, and hosted ConPTY surface to close AVUI-BCK-014.

### M4k-64 — AVUI/Python native Win32 preferred VT transport and strict tier selector (COMPLETE preferred tier, AVUI-BCK-014 remains ACTIVE; 1127 CTest / 1152 Python tests green; M4 ACTIVE)

- Added an inert production Windows Console VT transport behind a closed,
  injectable native API. Acquisition verifies standard Console handles,
  reserves the process Console exclusively, saves output/input modes and code
  pages, enables VT output with the documented newline-auto-return retry,
  selects UTF-8, enables window/mouse/VT input while disabling processed,
  line, echo, quick-edit, and insert modes, and rolls every partial failure
  back in exact reverse ownership order (AVUI-BCK-001/002/004/009/014).
- The transport reuses M4k-63 for bounded 64-record Console input batches,
  window-relative mouse coordinates, sticky resize, focus/mode gating, and
  Unicode/key translation. It caps individual writes at 64 KiB, completes
  partial writes, maps only documented transient memory/busy errors to
  recoverable would-block, bounds waits to the Win32 finite range, and moves
  asynchronous waits off the UI-writer thread. Fixed platform evidence
  advertises only the Console VT features actually owned: truecolor,
  cursor/title/focus/SGR mouse/UTF-8, with no invented paste, Kitty, hyperlink,
  or synchronized-output support.
- Added the production ctypes adapter for `Get/SetConsoleMode`, input/output
  code pages, `CONSOLE_SCREEN_BUFFER_INFO`, bounded `ReadConsoleInputW`,
  `WaitForSingleObject`, and partial `WriteFile`. Native handles and constants
  never cross the backend-internal protocol. Closed typed record conversion
  covers VK navigation/F1-F24/functional keys, modifiers including AltGr,
  buttons/wheels/motion, focus, and resize; the Windows test lane additionally
  asserts the native 20-byte `INPUT_RECORD` ABI while platform-neutral tests
  exercise every conversion map on the current host.
- Added `TieredWindowsBackend`: it delegates the complete Python `Backend`
  surface, selects VT on success, and invokes the legacy factory only for the
  dedicated `WindowsVtUnavailableError`. Invalid handles, duplicate ownership,
  unrelated acquisition faults, and output loss remain fatal and are never
  disguised as capability fallback. The preferred VT factory is exposed from
  `avui.backend` only on Windows; construction remains inert until initialize.
- All 21 Windows input/VT/selector cases pass under 25 hash seeds. Final gates
  are green: warning-clean native build; all 1127 CTest registrations and 1152
  Python tests; repository Ruff; strict mypy over 147 package files; Python
  bytecode compilation; generated-schema, unfinished-code, terminal-boundary,
  and diff checks. The current host proves the injected Win32 contract and
  native structure/mapping definitions but cannot execute kernel32 calls;
  those remain covered by the Windows-specific branch of the same tests.
  Next: implement the semantic legacy Console Backend and alternate-screen-
  buffer native adapter, connect the production tiered factory, then complete
  hosted ConPTY to close AVUI-BCK-014.

### M4k-65 — exhaustive progress matrix and runnable example gallery (COMPLETE documentation/example slice; 1135 CTest / 1156 Python tests green; M4 ACTIVE)

- Added `docs/progress_matrix.md` as the current implementation ledger. It
  accounts for all 342 canonical requirement rows in the checked-in files
  00–09, grouping only contiguous requirements with the same work/status,
  distinguishes C++ and Python parity where needed, lists the seven absent
  normative chapters and their blocked surfaces, and ends with the concrete
  dependency-ordered implementation queue. Do not convert the grouped status
  judgments into a completion percentage; missing chapters 10–16 mean the
  final denominator and several contracts are not yet available.
- Added six trusted declarative dashboards under `examples/declarative/`:
  process monitoring (`ps`, Grid), filesystem capacity (`df`, Dock), Git
  activity (`git log`, Stack/Split), environment browsing (`env`, Flex), user
  accounts (`getent passwd`, Grid/Stack), and a finite JSONL command stream
  (`python3`, Split). Every provider uses argv form without a shell and has
  explicit time/output/queue/freshness bounds. The dashboards deliberately
  require `--trust trusted`; `--render-once` does not activate providers and
  therefore paints their tables empty, while normal interactive `run` shows
  live command output.
- Added four standalone Python library consumers for transactional headless
  rendering, deterministic provider fan-out with virtual time, typed semantic
  command registration/invocation, and compiled tag queries. Added two
  warning-clean C++ consumers for `avui_core` headless transactions and an
  in-memory embedded `DeclarativeRuntimeHost`, built by the default-on
  `AVUI_BUILD_EXAMPLES` option. Both executables and native explain-layout
  validation of all six dashboards are registered with CTest.
- Added Python example regression coverage that imports public subpackages in
  a clean interpreter, executes every Python example as an external consumer,
  asserts the command/layout breadth of the declarative gallery, and validates
  every document through the Python ten-stage pipeline. This clean-process
  proof found a real public API defect: `avui.input.normalizer` imported
  runtime types eagerly, producing an `avui.commands` -> input -> runtime ->
  backend -> input cycle. The clock/event imports are now type-checking-only;
  postponed annotations preserve runtime behavior and `import avui.commands`
  is clean.
- Replaced the hello-only example guide with runnable trust, inspection,
  dependency, Python, and C++ instructions; linked the gallery and progress
  matrix from the root README. Final gates are green: warning-clean native
  build; all 1135 CTest registrations and 1156 Python tests; repository Ruff;
  strict mypy over 147 package files; Python/package/example bytecode
  compilation; generated-schema drift, new-example unfinished-code,
  terminal-boundary, and diff checks. M4k-66 below completes the semantic/
  native legacy Windows Console tier and production tiered factory; hosted
  ConPTY is the remaining Windows backend surface.

### M4k-66 — AVUI/Python semantic legacy Windows Console tier and production selector (COMPLETE direct Windows tiers, AVUI-BCK-014 remains ACTIVE for hosted ConPTY; 1135 CTest / 1166 Python tests green; M4 ACTIVE)

- Added the transport-independent `LegacyWindowsConsoleBackend`: inert
  construction, explicit lifecycle, honest 16-color/reduced-input capability
  projection, bounded semantic full-frame transactions, clipped clears,
  cursor/title handling, input normalization, resize settling, synchronous and
  asynchronous wake, recoverable-output escalation, and exact committed-frame
  shadow semantics. BMP single-scalar glyphs remain native; unsupported
  graphemes degrade deterministically to U+FFFD, wide continuations become
  styled blanks, colors/attributes reduce to the Console palette, and dropped
  glyph/link/input detail is counted (AVUI-BCK-001/002/009/010…014).
- Extended the injected Win32 Console API and its ctypes realization with the
  exact `CHAR_INFO`/cursor structures, color-bit conversion, alternate screen
  buffer creation/configuration/activation, bounded `WriteConsoleOutputW`
  frames, cursor/title updates, and typed recoverable errors. Acquisition owns
  a process-wide reservation and restores input mode, original buffer, title,
  handle ownership, and reservation in order; partial acquisition rolls back
  through the same path.
- Added the production `make_windows_terminal_backend` factory. It selects the
  native VT tier first and constructs the semantic legacy tier only for the
  dedicated VT-unavailable error, preserving all common bounds, discovery,
  input-normalizer, clock, and sequence configuration. The semantic backend
  and injected transport contracts remain importable cross-platform for
  deterministic tests; native factories are exported from `avui.backend` only
  on Windows.
- Added 10 platform-neutral behavioral/native-seam cases covering validation,
  capability and mode claims, exact frame reduction, recoverable shadowing and
  escalation, input/resize/async/EOF behavior, `RuntimeSession` ownership,
  alternate-buffer restoration and rollback, factory configuration mapping,
  and native ABI/color mapping. All focused cases pass under 25 hash seeds; 48
  nearby Windows/ANSI backend and input cases pass together.
- Final gates are green: warning-clean native build; all 1135 CTest
  registrations and 1166 Python tests; repository Ruff; strict mypy over 148
  package files; Python/package/example bytecode compilation; generated-schema,
  unfinished-code, terminal-boundary, and diff checks. The current non-Windows
  host proves the injected contract and structure/mapping definitions but
  cannot execute kernel32; the Windows-only branch checks native ABI sizes.
  M4k-67 below completes the Python hosted ConPTY surface; M4k-68 closes
  general Windows process Job Object ownership, and M4k-69 closes managed
  suspend/resume parity.

### M4k-67 — AVUI/Python hosted-child ConPTY sessions (COMPLETE AVUI-BCK-009/014 implementation, 1135 CTest / 1176 Python tests green with 3 native-Windows skips; M4 ACTIVE)

- Added the handle-free `HostedTerminalSpec`/`HostedTerminalSession` contract
  with direct argv, optional cwd and explicit environment overlay/clear,
  positive initial geometry, bounded raw VT input/output, synchronous and
  asynchronous wake, resize, running/exit state, rejected-input accounting,
  explicit tree termination, context management, idempotent close, and
  finalizer ownership. It is scenario-scoped to a child AVUI explicitly hosts:
  it is neither AVUI's own Backend nor a bundled terminal emulator
  (AVUI-BCK-005/009/014; D-24).
- Added the shared concurrency realization with atomic whole-write input
  rejection and a saturating counter, drain-before-EOF input close, chunked
  output reads, sticky EOF, and sticky fatal overflow/allocation/I/O states.
  Dedicated input, output, and process-monitor workers keep synchronous pipes
  off callers. Output overflow terminates the owned tree instead of dropping a
  VT byte; diagnostics expose only bounded native context/code or exception
  type, never child output or arbitrary exception detail.
- Added the ctypes Win32 adapter with dynamically qualified Windows 10 ConPTY
  entry points, exact `COORD`, startup/process, attribute-list, and Job Object
  structures, two host/pseudoconsole pipe pairs, UTF-16 command-line quoting,
  sorted case-insensitive Unicode environment blocks, suspended process attach,
  kill-on-close Job Object assignment before resume, resize, exit observation,
  and complete partial-start cleanup. All native handles and `HPCON` remain
  behind the injected private protocol. Natural exit closes the pseudoconsole
  while the output worker drains final bytes; explicit close converges through
  tree termination, worker joins, and ordered handle release.
- Added 10 platform-neutral cases for closed UTF-8 configuration, exact argv/
  environment encoding, queue bounds, drain/EOF, async wake, input/output/
  resize/exit flow, overflow and worker failure, concurrent/finalizer teardown,
  typed startup failures, public exports, and native structure sizes. Three
  Windows-only end-to-end cases additionally cover adversarial argv plus
  environment and exit, interactive input/resize/output, and descendant kill.
  The portable group passes under 25 hash seeds; 71 nearby backend/input/
  runtime cases pass together on the current host.
- Final gates are green: warning-clean native build; all 1135 CTest
  registrations; 1176 Python tests pass with only the 3 explicitly native-
  Windows ConPTY cases skipped on this non-Windows host; repository-owned Ruff;
  strict mypy over 150 package files; Python/package/example bytecode
  compilation; generated-schema, unfinished-code, terminal-boundary, and diff
  checks. AVUI-BCK-009/014 implementation is complete in both realizations;
  AVUI-PORT-001 remains partial until the Python native-Windows conditional
  lane runs in platform CI. M4k-68 below adds Job Object ownership to general
  Python command execution; M4k-69 closes managed suspension in both runtime
  realizations.

### M4k-68 — AVUI/Python Windows Job Object command execution (COMPLETE AVUI-DAT-014 implementation, 1135 CTest / 1181 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- Replaced the Python non-POSIX process-execution refusal with a private native
  Win32 adapter while preserving the existing `ExecSpec`/`ExecResult` public
  contract. Direct argv stays shell-free; explicit `shell: true` resolves the
  effective `COMSPEC`; argv, cwd, shell text, and environment now reject NUL
  and invalid UTF-8 before either platform reaches process creation. Windows
  command lines use the Microsoft C-runtime inverse quoting rules and enforce
  the `CreateProcessW` UTF-16 bound; environment overlays are case-insensitive,
  preserve inherited hidden drive-directory entries, and produce a sorted
  double-NUL Unicode block (AVUI-DAT-012/014).
- Added exact native startup ownership: inheritable child stdout/stderr/NUL
  handles are restricted through `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`; the
  child is created suspended with no console window; a fresh Job Object is
  configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`; assignment completes
  before `ResumeThread`; and every partial-start path terminates/waits the
  suspended process and releases attributes, pipes, process/thread, and job
  handles. Descendants inherit the non-breakaway Job Object and closing the
  owned job is a final tree-termination guarantee (AVUI-DAT-014/015).
- Added a bounded platform-neutral Windows supervisor over an injected native
  seam. `PeekNamedPipe`/`ReadFile` drains are chunk- and cycle-bounded; stdout
  is delivered incrementally and capped exactly at `max_output`; stderr
  capture/log/merge/ignore remains terminal-safe; output/idle callback faults
  are contained without leaking exception detail; timeout and cancellation
  terminate the Job Object atomically; `retain_stdout=False` keeps streaming
  memory bounded; and all outcomes preserve the existing structured result
  semantics used by command, command-stream, and file providers.
- Added five portable cases covering exact Windows argv/environment encoding,
  streaming/exit/stderr, exact overflow and callback containment,
  cancellation/timeout/native failures, and fixed-width Win32 ABI layouts.
  Two Windows-only end-to-end cases cover adversarial argv/environment/cwd/
  stderr/exit behavior and timeout termination of a delayed descendant. The
  69-test nearby execution/provider group is green on the current host.
- Final gates are green: all 1135 CTest registrations; 1181 Python tests pass
  with only the 3 ConPTY and 2 Job Object native-Windows cases skipped on this
  non-Windows host; repository Ruff; strict mypy over 151 package files;
  Python/package/example bytecode compilation; generated-schema,
  unfinished-code, terminal-boundary, and diff checks. AVUI-DAT-014 is now
  complete in both realizations; AVUI-PORT-001 still owns native-Windows CI
  proof. A matrix audit found that AVUI-RUN-006 was incomplete in both
  realizations; M4k-69 below closes that gap.

### M4k-69 — cross-runtime managed terminal suspension (COMPLETE AVUI-RUN-006, 1145 CTest / 1191 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- Added reusable terminal reacquisition to the C++ and Python headless,
  ANSI/VT, legacy Windows Console, and tiered Windows backends, plus Python
  curses. Re-entry drops stale decoder bytes, queued input, EOF/shutdown
  intent, resize state, and effective input modes; tiered Windows selection is
  performed again on every acquisition. `InputNormalizer.reset()` explicitly
  prevents partial ESC/text/paste state from crossing the terminal boundary
  (AVUI-BCK-001/002/004/006/013).
- Added managed `RuntimeSession.suspend_for` in both realizations and
  `suspend_for_async` in Python. The operation is UI-writer-only,
  non-nestable, and exception-safe: it commits pending work or clears by
  policy, releases the backend, enters SUSPENDED, runs/awaits external
  activity, reacquires input modes and freshly discovered capabilities/size,
  then returns to RUNNING only after a successful mandatory full repair.
  External-activity failures are rethrown after repair; resume failures drive
  ordered terminal-safe application shutdown (AVUI-RUN-006/007/025…031).
- Application suspension now gates queue lanes 1–4 and scheduler/provider
  timer dispatch while leaving lifecycle lane 0 serviceable. Pending ordinary
  work remains bounded/coalesced and drains after resume. FramePipeline adds
  FPS-bypassing lifecycle commits and clear-plus-full replay with recoverable
  retry; repair does not trust the pre-suspend terminal contents
  (AVUI-RUN-033/039, AVUI-REN-007/008/011…013).
- The native declarative host now snapshots the complete focus/modal scope
  stack, runs every widget suspend/resume hook, refreshes theme capabilities
  and title after reacquisition, restores focus, and only then commits the
  repair frame. `app.suspend` is a registered/catalogued semantic command and
  Ctrl+Z is an overrideable framework default. Its injected activity seam is
  deterministic for tests/embedders; the default uses SIGTSTP on POSIX and the
  native command interpreter on Windows.
- Regression coverage exercises resize rediscovery, focus restoration,
  queued-provider/timer gating, sync and async activity, activity failure,
  nested-call rejection, clear policy, forced-repair retry, and backend/
  decoder reacquisition across the portable platform seams. Final gates are
  green: warning-clean incremental build; all 1145 CTest registrations; 1191
  Python tests with only the existing 3 ConPTY and 2 Job Object native-Windows
  cases skipped; focused Ruff and strict mypy; and clean diff checks. Next:
  re-audit the remaining locally specified M4/M5 surface and implement the
  next dependency-complete gap without inventing formats owned by missing
  specification files.

### M4k-70 — cross-runtime managed transform placement (COMPLETE AVUI-DAT-036, 1148 CTest / 1197 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- Corrected a progress-matrix overstatement found by auditing the exact
  AVUI-DAT-036 clause: both binding engines previously evaluated every
  transform on the UI-writer context. Existing parse-node/evaluation/regex
  budgets and unrelated worker pools did not prove that CPU-heavy transforms
  were movable.
- `TransformRegistry` now records a trusted `Inline`/`ManagedWorker` placement
  for each registered transform in C++ and Python. Declarative bindings still
  name only closed registered transforms or bounded expressions, so a document
  cannot weaken placement selected by trusted registration code. Built-ins and
  restricted expressions remain inline because their existing invocation
  budgets bound them.
- A binding runs inline registrations on the writer and pauses its chain only
  when it reaches a managed-worker registration. Each binding permits exactly
  one managed call in flight, leaving subsequent samples in its already-
  bounded `BindingQueue` so `every-sample` order and configured coalescing/drop
  policy remain exact. A successful lane-2 completion resumes at the following
  chain member, including another managed member when declared. Type checking,
  target
  validation, model/widget assignment, presentation changes, and failure
  policy execution remain on the writer context.
- C++ lazily owns the existing bounded `ThreadExecutor` from the first heavy
  binding and supports an injected executor for embeddings. Python adds the
  public bounded, non-blocking `TransformExecutor` with submitted/rejected/
  completed/exception counters and the same lazy/injected engine ownership.
  Saturation never blocks or grows a queue: it becomes a
  `transform.worker_busy` binding failure with exact transform name/index.
  Binding counters separately expose submitted/rejected/completed work;
  detach/generation guards discard stale completions safely.
- Coverage proves off-writer execution, lane-2 assignment, worker-side failure
  routing, keep-last-good behavior, saturation, executor lifecycle/failure
  containment, stale-completion discard, and ordered three-sample delivery
  while the first transform is blocked. Final gates are green: warning-clean
  C++ build; all 1148 CTest
  registrations; 1197 Python tests with only the existing 3 ConPTY and 2 Job
  Object native-Windows skips; repository Ruff; strict mypy over 152 package
  files; generated-schema and bytecode checks; unfinished-code and clean diff
  checks. This next-step note is superseded by M4k-71 below, which completes
  AVUI-RUN-032 and the locally realizable AVUI-AGT-016…017 interrupt surface.

### Backlog (milestone order, from spec staging labels)

- **M1** (COMPLETE): backend interface + headless backend + capability profile
  (`avui.caps/v1`), Cell/Canvas/Painter, DisplayList (`avui.display/v1`),
  DamageSet + diff engine, 10-stage frame pipeline, event schema
  (`avui.event/v1`), golden-test harness (M1a/M1b), Unicode text engine
  (UAX #29/#11, bundled 15.1.0 tables, M1c). The `test` provider rolls into
  M3 (providers).
- **M2** (COMPLETE): core containers (stack/dock/overlay/scroll), tag
  predicate core + tag index (M2a), style/theme engine (M2b), layout engine
  + core container policies (M2c), FocusManager + modal trapping, input
  normalization, command system + keymaps, event routing, pub/sub channels,
  and pipeline wiring of the style/layout engines (M2d).
- **M3** (COMPLETE): widget base/reactive properties/registry; providers;
  command/process execution, parsers, and backpressure; models, bindings, and
  transforms; all eight baseline widgets, core containers, virtualization,
  clip chains, 12 built-in factories, full-pipeline golden coverage, and the
  overlay stack with cursor/title/hit-test integration.
- **M4** (current): M4a-1 source parsing/schema identification and M4a-2
  local include composition/typed interpolation are done; M4b-1 publishes the
  shared generated schema and completes C++ stage 5; M4b-2 publishes the
  profile matrix and completes stages 6–7; M4c-1 publishes the lint catalog
  and completes stage 8; M4c-2 completes inert security/capability stage 9;
  M4d-1/2 complete registered widget schemas/defaults and inert construction-
  plan/post-build stage 10; M4e-1/2/3/4/5/6 complete Python stages 1–10 plus
  shared diagnostic/composition/resolution/semantic/security/construction
  corpora; M4f-1 exposes `validate`/`check` and canonical `config normalize`;
  M4f-2 publishes schema/version metadata; M4f-3 adds resolved/redacted
  inspection; M4g-1 completes the typed, layered, side-effect-free capability
  discovery seam; M4g-2 establishes the production POSIX terminal session in
  its separate target with restoration, I/O, self-pipe resize, and terminfo;
  M4g-3 completes the direct ANSI/VT Backend's bounded transaction, normalized
  input/enhancement, EOF lifecycle, and resize-settle behavior; M4g-4 completes
  bounded startup probes/cache and real PTY/VT-parser conformance; M4g-5
  completes the backend-neutral single-writer runtime session and real PTY
  runner path; M4h-1 adds the typed declarative property-assignment seam.
  M4h-2 turns validated plans into strict owned widget forests; M4h-3 builds
  every core model kind and injects collection models into ListView/Table;
  M4h-4 constructs the explicit reactive binding graph with initial model/
  widget synchronization; M4h-5 completes every built-in writable binding
  adapter, including Table's union-shaped filter; M4h-6 constructs the inert
  provider graph and starts it only after dependent subscribers exist; M4h-7
  adds native declarative command aliases and live tracked keymaps; M4h-8
  wires ProgressBar scalar and TextView bounded-stream model shorthands through
  the same binding lifecycle; M4h-9 compiles declarative named transforms into
  the shared runtime registry; M4h-10 mounts and activates the selected view
  through the complete backend-neutral declarative runtime host; M4h-11 adds
  the native runner and stable Python `avui run` bridge with restricted-by-
  default trust enforcement; M4i-1 completes Windows Job Object process-
  provider execution; M4i-2 completes the preferred Windows Console VT tier;
  M4i-3 completes the semantic legacy Console API fallback and typed tier
  selection; M4i-4 completes bounded ConPTY sessions only for AVUI-hosted
  children; M4j-1 completes the `TERM=dumb` and explicit render-once/plain-text
  runner path; M4j-2 exposes the final settled layout derivation through
  non-executing, equivalent text/JSON `explain-layout` output; M4j-3 completes
  the read-only `doctor` report and its five required environment checks;
  M4j-4 completes point-of-use secret-provider injection/resolution and lets
  an embedding supply real value-free doctor reachability probes; M4j-5
  completes theme/style-only live reload and the native/Python
  `--theme NAME|PATH` path without opening broader configuration reload.
  M4k-1 starts the native Python core with geometry, render artifacts,
  damage/diff, canonical capability data, virtual time, and the deterministic
  transactional headless backend; M4k-2 adds exact-pinned Unicode 15.1 text,
  sanitization/position domains, and bounded Painter parity; M4k-3 completes
  the deterministic ten-stage frame pipeline; M4k-4 completes the bounded
  queue/scopes/scheduler, Application lifecycle, and asyncio-native single-
  writer RuntimeSession; M4k-5 completes the Python-first POSIX stdlib-curses
  Backend, including real PTY output/resize/restoration; M4k-6 completes the
  normalized tag model, shared bounded predicate compiler/combined selectors,
  and incremental query-planned tag index; M4k-7 completes semantic tokens,
  shared-core style selectors, canonical themes/glyphs/non-color guarantees,
  the fixed cached cascade, capability degradation, and atomic pipeline/backend
  theme invalidation; M4k-8 completes canonical bounded layout units, exact
  track distribution, box/overflow/inspection/oscillation contracts, all nine
  container policies, and frame-pipeline settle/fallback wiring; M4k-9a adds
  the typed reactive property/coordinator/transaction contract with bounded
  observers and erased construction assignment; M4k-9b completes the common
  Widget dual interface, owned lifecycle tree, seven-state data presentation
  machine, and typed stable-name registry/factory/decorator; M4k-10 adds native
  Label plus Stack/Dock/Overlay/ScrollView widgets, queue-mediated marquee,
  clipped descendant painting, retained scroll requests, and schema-backed
  factories; M4k-11 adds the total registered-name transform service and all
  built-ins plus native ProgressBar range/format/render/presentation/animation
  behavior, expanding the baseline catalog to six types; M4k-12a adds the
  shared EventEmitter, canonical key/chord identity, all-layer Keymap, and
  semantic CommandRegistry; M4k-12b completes the central FocusManager. The
  M4k-12c two-phase EventRouter and concrete WidgetTree service/lifecycle
  wiring complete the shared interaction substrate; M4k-13 adds the complete
  native Button, correlated async/confirmation lifecycle, and seventh baseline
  registration; M4k-14 adds the complete grapheme-safe, privacy-preserving
  TextInput plus runtime validator/clipboard seams and eighth registration;
  M4k-15 adds the complete bounded multiline TextBuffer and revision-keyed wrap
  cache; M4k-16 adds the complete virtualized TextView with stable scrolling,
  follow, bounded search, highlights, selection/copy, SGR opt-in painting, and
  ninth baseline registration; M4k-17 adds the complete multiline TextArea
  editor with grapheme mutation, visual navigation, cursor/selection,
  clipboard, search/highlights, and tenth registration; M4k-18 adds the
  observable scalar/object/keyed-list/selection foundation, stable-key
  virtualization and selection, and the shared item-renderer service; M4k-19
  adds the complete keyed, virtualized ListView with bounded filtering/sorting,
  interaction, accessibility, export, and eleventh registration; M4k-20 adds
  bounded record retention/accounting and the typed observable TableModel;
  M4k-21 completes native Table and the twelve-type baseline registry; M4k-22
  closes full-catalog production-pipeline and cross-layer overlay integration;
  M4k-23 completes the native sample envelope, exact provider FSM, manager,
  retry/freshness scheduling, and real static/callable/timer/test foundation;
  M4k-24 completes all eleven native total parsers, incremental hostile-byte
  preprocessing, and deterministic bounded regex parity; M4k-25 adds managed
  POSIX process-tree execution, bounded worker ownership, typed failures,
  sandbox hooks, and exact streaming redaction; M4k-26 adds bounded point-of-
  use secrets plus non-recursive command parameter resolution, sandbox/parse/
  result integration, and whole-operation worker ownership; M4k-27 adds the
  real managed pull CommandProvider with complete scheduling, overlap,
  rebinding, lifecycle-isolation, and manager delivery; M4k-28 adds the real
  bounded push/append CommandStreamProvider, exact 512-record/50-ms batching,
  source-pausing buffer backpressure, stream retry/rebind/generation ownership,
  and stable command/command-stream factories. M4k-29 completes native bounded
  file read/tail, M4k-30 adds the closed Linux system-provider surface, and
  M4k-31 completes lifecycle-scoped typed channels plus their bounded provider;
  M4k-32 completes the native core provider matrix with combined derivations;
  M4k-33 adds the missing per-binding bounded-queue stage, and M4k-34 adds the
  canonical binding declaration/reference/error and widget endpoint contract;
  M4k-35 adds live endpoint/transform resolution and executable bounded
  restricted expressions; M4k-36 adds scoped one-way subscriptions, bounded
  lane-2 delivery, target assignment/merge, and every declared null/error
  policy with inspector-visible accounting; M4k-37 completes monotonic
  freshness presentation, binding-window precedence, exact stale timers, and
  recovery; M4k-38 adds the application-owned graph, canonical addresses,
  atomic lifecycle scopes, resolved cycle diagnostics, and transitive provider
  reverse lookup; M4k-39 completes all three binding directions with target
  observation, write-back, path snapshots, exact-direction/overlap cycle
  checks, and teardown-safe echo suppression; M4k-40 closes native Python
  Checkbox/RadioGroup/Toggle runtime, staged factories, configuration,
  bindings, and headless-pipeline parity without changing the twelve-type
  baseline; M4k-41a adds the bounded indexed native `TreeModel` substrate with
  atomic structural mutation and exact stable-key semantics; M4k-41b completes
  native `TreeView`, lazy branch isolation, staged registration, configuration,
  bindings, and headless-pipeline parity; M4k-42a adds the shared native choice-
  surface runtime core, and M4k-42b completes its separate staged registry,
  schema/config/binding, and real headless-pipeline integration; M4k-43a/b add
  native Dialog, safe modal restoration, the concrete Button-confirmation
  service, and separate staged factory/config/binding/headless-pipeline parity;
  M4k-44 completes native StatusBar/NotificationCenter, typed provider-refresh
  services, bounded focus-neutral overlays, policy/history, staged factories,
  binding, and real headless-pipeline parity; M4k-45 completes native Canvas,
  typed registered/in-code renderer execution, immutable context, local
  bounded Painter auditing, staged factory/config/binding, and headless frame-
  metric parity; M4k-46 connects exact live custom-widget registries directly
  to inert declarative catalogs without factory execution and proves explicit
  config-aware materialization; M4k-47 adds native Flex/Grid wrappers with
  bounded live properties, staged factories, configuration/binding, clipped
  child painting, and exact headless-pipeline integration; M4k-48 adds the
  themed Frame/panel wrapper, collapsed shell/dot painting, exact-one-child
  declarative shape, and staged live/headless integration; M4k-49 adds native
  Tabs/ViewStack with mounted inactive-page retention, per-page focus history,
  bounded atomic switching, staged live integration, and a two-frame headless
  transition; M4k-50 completes native SplitPane with bounded live ratios and
  minima, themed pointer-captured dividers, persistent resize results, staged
  live integration, and a two-frame headless transition. The published staged
  Python container runtime set is now complete. M4k-51 adds the exact native
  Schema 3.1 control-object address codec and closes a decoded-reserved-ID edge
  in the shared C++ codec; M4k-52 ports named live/frozen selections and exact
  `avui.selection/v1` inspection onto that codec and the native tag index;
  M4k-53 adds the shared structured group-result engine plus total visibility/
  enablement rows for query and selection targets; M4k-54 adds heterogeneous
  atomic per-target property assignment over the same engine; M4k-55 adds
  central-eligibility focus-first behavior and no-match diagnostics; M4k-56
  adds provenance-safe style-class application/removal and live restyling;
  M4k-57 adds local semantic-command invocation with exact preflight, member
  context, enablement, async acceptance, and isolated status accounting;
  M4k-58 adds transitive local provider refresh with lifecycle-aware manager
  delegation, per-request deduplication, and deterministic result aggregation;
  M4k-59 closes shared selector-consumer and implementable legacy-mapping
  parity with one cross-runtime corpus; M4k-60 adds the shared bounded raw VT
  input normalizer required by the direct backend; M4k-61 completes the
  transport-independent direct ANSI/VT engine; M4k-62 completes its native
  POSIX transport, discovery/probes/cache, signal-safe resize, and native
  async wake; M4k-63/64 add Windows input translation and the preferred VT
  transport/selector; M4k-66 adds the semantic legacy tier; M4k-67 completes
  hosted ConPTY; M4k-68 adds Python Windows Job Object command execution; and
  M4k-69 completes cross-runtime managed terminal suspension and the native
  declarative Ctrl+Z path.
  The remaining-CLI audit is complete: `config migrate` is gated because the
  only published version is v1 and no transform chain or output destination is
  specified; an identity migration is forbidden.
  The file-10/13/14-owned record/replay, broader reload/persistence, and
  security-matrix surfaces remain open; Python direct VT/Windows remains
  staged behind AVUI-BCK-014.
- **M5** (ACTIVE): M5a-1 completes the C++ named live/frozen selection-set
  core and exact `avui.selection/v1` output (AVUI-TAG-016…018); M5a-2 completes
  the uniform structured group-operation engine plus total visibility and
  enablement rows (AVUI-TAG-019); M5a-3 completes heterogeneous atomic batch
  property assignment (AVUI-TAG-020); M5a-4 completes focus-first-eligible
  (AVUI-TAG-021); M5a-5 completes apply/remove style class (the independently
  implementable portion of AVUI-TAG-023); M5a-6 completes local application-
  authority command invocation (AVUI-TAG-022, with its external capability
  clause gated on file 10); M5a-7 completes the local refresh-providers row
  with provider lifecycle/overlap and transitive reverse-binding integration
  (AVUI-TAG-019); M5a-8 completes shared selector-consumer parity and the
  implementable legacy-mapping audit (AVUI-TAG-024/025), while AVUI-TAG-026
  remains gated on files 10/13. M4k-52 gives Python full M5a-1 parity and
  M4k-53 gives it M5a-2 parity; M4k-54 gives it M5a-3 parity; M4k-55 gives it
  M5a-4 parity; M4k-56 gives it M5a-5 parity; M4k-57 gives it local M5a-6
  parity; M4k-58 gives it local M5a-7 parity; M4k-59 gives it M5a-8 parity. All
  locally implementable M5a rows now have Python parity; re-audit the remaining
  ungated M4/M5 surface next.
  M5b-1 completes
  Checkbox/RadioGroup/Toggle and
  their declarative catalog/profile integration (AVUI-WID-023); M5b-2
  completes TreeView, its indexed model substrate, and declarative runtime
  integration (AVUI-WID-022/028…031); M5b-3 completes Select/Menu/
  CommandPalette and optional bounded submenus over the shared overlay/focus/
  command infrastructure (AVUI-WID-024/036); M5b-4 completes Dialog, safe
  modal restoration, and the concrete default Button-confirmation path
  (AVUI-WID-014/025); M5b-5 completes StatusBar/NotificationCenter with
  bounded noninterfering overlays, policy/history, and provider refresh
  (AVUI-WID-007/027); M5b-6 completes Canvas, registered renderer metadata,
  local bounded callback painting, strict/development Painter faults, and
  production clip accounting (AVUI-REN-004, AVUI-WID-026/032/034/035); M5b-7
  completes the executable custom-type registration/declarative path and inert
  C++/Python catalog snapshots (AVUI-WID-032/035); M5c-1 completes Flex and
  Grid policies, widgets, live declarative bindings, generated profile parity,
  and headless golden coverage; M5c-2 completes the themed Frame/panel box-
  model container and exact-one-child declarative path; M5c-3 completes the
  mounted-state-preserving Tabs/ViewStack container and atomic switch path;
  M5c-4 completes weighted, minimum-constrained SplitPane with captured divider
  dragging and persistent exact ratios, completing the staged Table 5.6
  container set (AVUI-LAY-011). Export/snapshot, filtered-inspector control,
  migration fixtures, tag telemetry, config packages/lockfile, and Python
  VT/Windows backends remain.
- **M6** (PARTIAL): M4k-72 implements the ordinary `agent-repl` profile
  declaration plus the complete bounded `agent-transcript` widget/model and
  streaming bridge in both runtimes (AVUI-AGT-001/002/004/005), and closes
  the concrete transcript projection in AVUI-AGT-016. Composer and the other
  locally specified profile widgets remain. Process isolation, framed IPC,
  ABI/host, MCP/AHP, persistence, and security portions remain gated on the
  missing specification chapters.

## 7. Working agreements

- Commit often, small logical commits, conventional style, cite AVUI-* IDs.
- After any milestone or structural change: update THIS file, then commit it
  with (or before) the code.
- Spec files 10–16 are present. Treat the full 00–16 set as authoritative and
  replace historical `TODO(spec file 1N)`/spec-gated assumptions as each
  implementation area is touched.
- Python core porting is active under M4k. Unicode text, Painter, frame
  pipeline, runtime queue/scopes/scheduler, Application lifecycle, async
  RuntimeSession, POSIX curses, tag/predicate/index, and semantic style/theme
  resolution are complete, as are native layout, all nine container policies,
  inspection, oscillation fallback, pipeline wiring, typed reactive
  properties, the Widget dual interface, owned lifecycle tree, data
  presentation states, typed registry, native Label, and the core
  Stack/Dock/Overlay/ScrollView widget wrappers, the registered-name transform
  service and built-ins, native ProgressBar, canonical key identity, layered
  Keymap, semantic CommandRegistry, central FocusManager, two-phase EventRouter,
  concrete WidgetTree interaction wiring, native Button, native TextInput with
  validator/clipboard injection, and the bounded multiline TextBuffer/wrap-
  cache substrate are complete, as is native TextView with stable follow/
  scrolling, bounded search, highlights, selection/copy, and safe SGR opt-in,
  plus native TextArea with grapheme-safe multiline editing, visual navigation,
  cursor/selection, clipboard, and search. The observable scalar/object/keyed-
  list/selection foundation, atomic stable-key merges, deterministic
  virtualization/selection primitives, and item-renderer service are complete.
  Native ListView and Table are complete with bounded filter/sort, keyed
  interaction, O(visible) paint, accessibility, export, and lifecycle cleanup;
  the bounded record buffer and TableModel substrate are complete too. The
  all-factory production-pipeline golden and cross-layer overlay audit are now
  complete. The immutable provider envelope, exact lifecycle/manager,
  retry/freshness scheduler, and real static/callable/timer/test foundation are
  complete too, as are all eleven total parsers, configured incremental byte
  decoding, cross-chunk terminal-sequence containment, exact-JSON validation,
  and the deterministic step-bounded regex VM. Managed POSIX process-tree
  execution, bounded worker ownership, stderr policy, typed failure records,
  sandbox hooks, and deterministic streaming redaction are complete too, as is
  the bounded point-of-use secret and resolved command/parameter/parser layer.
  Command pull/stream lifecycle and rebinding, native file read/tail, the
  closed Linux system surface, and lifecycle-scoped typed channels with their
  bounded provider are complete. The combined provider now closes the ten core
  stable names, and the per-binding bounded queue closes the backpressure
  substrate. The canonical declaration/reference/error records and explicit
  widget-property adapter registry now close the inert binding endpoint
  contract. Live endpoint resolution and both registered/restricted transform
  paths are complete too, as are scoped one-way subscriptions, bounded lane-2
  pumping, path/null/transform/type/validation/assignment stages, all error
  policies, newest-32 diagnostics, and provider freshness with monotonic scoped
  stale timers and recovery. The application-owned binding graph now adds
  canonical addresses, validation/cycle diagnostics, lifecycle scopes, stable
  graph operations, and transitive provider reverse lookup. All three binding
  directions are now executable with target observation, write-back,
  path-aware notification filtering, and synchronous/asynchronous echo
  suppression. Native Checkbox, RadioGroup, and Toggle now close the first
  staged Python widget-runtime gap with schema-backed factories, binding,
  interaction, accessibility, persistence, and headless-pipeline coverage.
  Native `TreeModel` and `TreeView` are complete with staged factories,
  configuration, binding, interaction, lazy loading, accessibility,
  persistence metadata, and headless-pipeline coverage. Native `Select`,
  `Menu`, and `CommandPalette` are complete with shared runtime behavior,
  separate staged factories, schema-backed configuration, binding proof, and
  headless-pipeline integration. Native `Dialog` and the concrete bounded FIFO
  Button-confirmation service are complete with focus-safe modal/modeless
  overlays, staged factory/config/binding proof, and headless-pipeline
  integration. Native `StatusBar` and `NotificationCenter` are complete with
  transitive provider refresh, bounded noninterfering timed overlays, policy/
  history/commands/accessibility, staged factory/config/binding proof, and
  headless-pipeline integration. Native `CanvasWidget` and its typed renderer
  registry are complete with runtime-only callbacks, immutable resolved-style
  context, local bounded Painter enforcement, strict/production fault policy,
  staged factory/config/binding proof, and headless-pipeline drop accounting.
  The executable custom-widget registration/inert-catalog bridge is complete.
  Native Flex/Grid widgets are complete over the existing layout policies with
  staged schema/factory/config/binding/headless integration. Native Frame/panel
  is complete with themed decoration, live properties, collapsed presentation,
  and exact-one-child declarative integration. Native Tabs/ViewStack is
  complete with mounted hidden inactive pages, retained local state, focus
  history, bounded activation, and staged live/headless integration. Native
  SplitPane completes the published staged container set with live bounded
  weights/minima, persistent resize ratios, themed pointer-captured dividers,
  and staged live/headless integration. The exact Python Schema 3.1 address
  codec now also closes the reusable control-object identity foundation, and
  native named live/frozen selections provide exact address/revision/dangling/
  reason inspection over it. The uniform group engine now adds stable snapshots,
  complete per-target accounting/failure isolation, and focus-safe total state
  operations plus heterogeneous atomic property assignment against each
  target's own declaration and document-ordered focus-first-eligible through
  the central FocusManager, plus provenance-safe style-class mutation through
  the live index/style path and local semantic-command invocation with exact
  preflight/member context/outcome isolation, plus transitive lifecycle-aware
  provider refresh with per-request deduplication and exact result aggregation.
  The one shared cross-runtime selector corpus now also proves direct/index/
  style/channel parity; no legacy scan, immediate-printing, or panel shim
  exists. Audit the remaining locally specified Python gaps
  dependency-first; do not infer surfaces owned by missing files.
  Continue direct VT/Windows dependency-first under AVUI-BCK-014: M4k-60 has
  completed the shared raw-input normalizer and M4k-61 the direct transaction
  engine; M4k-62 completes the native POSIX discovery/transport path; M4k-63
  completes platform-neutral Windows Console input translation; M4k-64
  completes the native preferred Win32 VT transport and strict typed selector;
  M4k-66 completes the semantic/native legacy Console tier and production
  tiered direct-backend factory; M4k-67 completes scenario-scoped hosted
  ConPTY; M4k-68 completes Python Windows Job Object command execution and
  AVUI-DAT-014; M4k-69 completes AVUI-RUN-006 with reusable backend
  reacquisition, sync/async managed activities, bounded queue/timer gating,
  focus/widget/theme restoration, and forced full repair. AVUI-BCK-009/014 and
  AVUI-RUN-006 implementation are complete. M4k-70 closes AVUI-DAT-036 with
  trusted inline/managed-worker registration, lazy bounded execution,
  per-binding ordered lane-2 completion, and error-policy/counter integration.
  M4k-71 completes AVUI-RUN-032 and AVUI-AGT-017. M4k-72 completes the
  ordinary profile declaration and bounded transcript/streaming surface
  (AVUI-AGT-001/002/004/005) and closes AVUI-AGT-016 with a real active-block
  `CANCELLED` projection. Continue the remaining ungated agent-profile surface
  dependency-first with `agent-composer` (AVUI-AGT-006); do not invent
  missing-file persistence/control/security formats.
- Verify before committing: `scripts/build.sh` warning-free (avui_core under
  -Wall -Wextra -Wpedantic), `scripts/test.sh` green, grep sweep for terminal
  APIs in avui_core.
- `scripts/format-check.sh` is not currently a usable gate: no repository
  `.clang-format` matches the established style, so the command reports the
  whole tree. Do not mechanically reformat the project as part of feature work.

## 8. Resolved worktree incident (2026-08-27)

Earlier interrupted runs left unvetted M3e files outside CMake. M3e-1 audited
and integrated that work, added the missing Label/container implementations
found in the tree, and covered it with tests. Two defects were found during the
recovery: narrowed Painter clear used the wrong relative origin, and a
pre-layout ScrollView request was clamped away against a stale empty extent.
Both are fixed and regression-tested. There is no longer abandoned or unwired
M3e-1 code; continue from the remaining-type list in the Backlog above.

## 9. Current handoff (2026-08-30)

### M4k-71 — staged interrupt policy (COMPLETE AVUI-RUN-032 and AVUI-AGT-017; AVUI-AGT-016 PARTIAL, 1161 CTest / 1207 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- C++ and Python now expose a backend-neutral `InterruptController` with a
  declarative `settings.interrupt` policy. The first `Ctrl+C` cancels every
  registered live foreground `Scope`; its per-scope callback is the integration
  seam for marking an eventual agent transcript block `CANCELLED`. An idle
  first press emits the exact required hint, and a second press within the
  inclusive, monotonic, configurable window (1000 ms by default) opens the
  concrete Dialog confirmation service before orderly shutdown.
- TextInput, TextView, and TextArea own `Ctrl+C` while they have an active
  selection: they copy, clear the selection, and stop propagation. With no
  selection the chord reaches `app.interrupt`. `Ctrl+Q` requests ordinary
  application shutdown. The `agent-repl` profile maps `Ctrl+\` to immediate
  force-quit confirmation, with an orderly last-resort shutdown only if that
  confirmation surface is unreachable.
- All ordinary chord rows remain rebindable through the layered keymap with
  normal conflict diagnostics. Emergency semantic fallbacks are F10
  (`app.quit`) and F12 (`app.diagnostics_dump`), so user keymaps retain control
  of the profile chord set without removing recovery access.
- POSIX ANSI/VT and curses adapters translate `SIGINT`, `SIGQUIT`, and resize
  through bounded self-pipes and restore the exact prior handlers. Direct
  Windows adapters install bounded console-control queues and wake events;
  Python's Windows adapters use bounded handler queues. Handlers only record
  and wake. Normalized key events enter ordinary runtime dispatch after an
  output transaction, so no cancellation, rendering, confirmation, or teardown
  runs inside a handler or midway through a frame.
- Coverage spans controller validation/counters/lifetime pruning, exact
  double-press boundaries, confirmation acceptance/rejection/unavailability,
  declarative host wiring, profile/default/override keymaps, selection-copy
  precedence in all three text controls, injected signal-during-transaction
  ordering, POSIX handler restoration, curses control routing, and Windows
  transport seams. Final gates: warning-clean C++ build; 1161/1161 CTest;
  1207 Python tests passed with only the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over 153 package files.
- `AVUI-RUN-032` and `AVUI-AGT-017` are complete in both realizations.
  `AVUI-AGT-016` remains intentionally partial only because its required
  concrete transcript `CANCELLED` projection depends on the not-yet-built
  AVUI-AGT-004 transcript; the controller callback and cancellation mechanics
  are ready. Next: start the cohesive `agent-repl` surface dependency-first
  with AVUI-AGT-001…006 profile declaration, transcript, and composer models,
  while leaving missing-file control/persistence/security formats gated.

### M4k-72 — `agent-repl` transcript and generic streaming parity (COMPLETE AVUI-AGT-001/002/004/005/016; AVUI-AGT-003 PARTIAL, 1170 CTest / 1218 Python tests green with 5 native-Windows skips; M6 PARTIAL)

- The generated profile matrix now admits the stable `agent-transcript` type
  only in `agent-repl` and `trusted`; `agent-repl` still extends `dashboard`
  through the ordinary profile mechanism. Both live widget registries, inert
  declarative catalogs, closed config schemas, factories, focus metadata, and
  the two transcript command names are wired. A declarative runtime-host test
  constructs the real type and applies `timestamp_mode` through the generic
  property path.
- C++ and Python expose matching append-only `AgentTranscriptModel` APIs with
  monotonic block IDs; the closed user/assistant/system/tool role set; required
  tool name/call-ID metadata; all six status markers; terminal status
  transitions; collapse state; absolute/relative timestamps; sanitized text
  and metadata; immutable inspection snapshots; observer changes; and exact
  dropped/truncated/gap counters. Defaults are 10,000 blocks, 256 KiB per
  block, 16 MiB total content, 100,000 retained lines, and drop-oldest
  eviction only at block boundaries. Relative timestamp headers correctly
  rebase when eviction changes the retained origin.
- `AgentTranscript` specializes the ordinary virtualized `TextView`: it keeps
  stable projected line identities, inherits follow/pause/search/grapheme
  selection/copy and bounded Painter behavior, adds visible role/status text,
  collapse/timestamp commands, tool/error qualifiers, optional tool trace IDs
  for inspector/transcript correlation, and per-block semantic accessibility
  records. The committed
  `m4_agent_transcript_statuses.jsonl` headless golden contains PENDING,
  STREAMING, COMPLETE, FAILED, CANCELLED, and INTERRUPTED-GAP rows, proving
  non-color-distinct rendering through the full display-list pipeline.
- Generic Python line/token/event streaming adapters now match the existing
  C++ primitives, including bounded record buffers, sequence policies and
  explicit gap markers. Both token adapters validate cadence and can flush a
  pending frame at its monotonic deadline without waiting for another producer
  chunk. `AgentTranscriptStream` uses only that adapter/sequencer path: token
  batches append to the open assistant/tool model block, a gap atomically
  finishes the segment and inserts one ordered INTERRUPTED-GAP block, and a
  fresh streaming segment follows it. Stream callbacks never paint.
- The staged interrupt controller is now tested against a concrete transcript:
  cancelling a registered foreground turn transitions its active streaming
  block to CANCELLED in both direct unit tests and the declarative host. This
  closes the only clause that left AVUI-AGT-016 partial in M4k-71.
- Final gates: warning-clean `scripts/build.sh`; 1170/1170 CTest; 1218 Python
  tests passed with the existing 3 ConPTY and 2 Job Object native-Windows
  skips; repository Ruff; strict mypy over 155 package files; generated-schema
  drift check; and clean `git diff --check`. `AVUI-AGT-003` remains partial
  because Table 10.1 has five more stable profile widget types. Next:
  implement the bounded `agent-composer` and its history/completion/template
  seams under AVUI-AGT-006, leaving approval/control/persistence/security
  clauses gated where files 10, 13, and 14 own their formats.

### M4k-73 — bounded `agent-composer` (COMPLETE AVUI-AGT-006…008; AVUI-AGT-003/022 PARTIAL; 1180 CTest / 1227 Python tests green with 5 native-Windows skips; M6 PARTIAL)

- C++ and Python now expose matching native `AgentComposer` widgets registered
  under the stable `agent-composer` name for the `agent-repl` and `trusted`
  profiles. The widget specializes the ordinary `TextArea`, remains inside the
  shared widget/property/command/inspection/accessibility/rendering systems,
  and has closed declarative schemas plus public library exports.
- Editing is grapheme-domain and multiline, with a 500-entry default bounded
  history ring, scratch-draft restoration, count- and byte-bounded undo/redo,
  exact pending-submit snapshots, and sync or async submission. Completion of
  an older async submission clears only its captured draft; edits made while it
  is pending are preserved.
- Paste is strict and atomic. Every path strips terminal escapes and controls
  while retaining structural LF/tab, rejects truncated or oversized input at a
  configurable 256 KiB default below the generic 1 MiB transport ceiling,
  inserts one undo atom, marks the pasted range, and never submits. The shared
  sanitizer gained an explicit drop-control policy and tab-preservation option;
  ordinary text controls retain their previous behavior.
- Completion providers and highlight transforms are stable-name runtime
  registrations rather than serialized callbacks. Completion runs through the
  scheduler/runtime completion lane, defaults to a 200 ms deadline and 200
  retained candidates, supports cancellation, and degrades to normal editing
  with bounded diagnostics on timeout, saturation, or failure. Highlighting is
  inline and bounded. Plain-data prompt-template assets perform bounded scalar
  parameter expansion into an editable draft.
- External editing uses the managed runtime suspension contract. The
  declarative C++ host wires the service through `RuntimeSession::suspend_for`,
  and both direct-embedding APIs expose managed editor adapters. Real headless
  acceptance tests prove application/queue/focus suspension, committed output,
  terminal release, capability and size rediscovery, full-frame repair, and
  sanitized reread before replacement.
- Composer commands cover submit, cancel, history, undo/redo, completion,
  template expansion, and external editing. Default profile bindings include
  Enter submission, Ctrl+J newline, Alt+Up/Down history, Ctrl+Z/Shift+Ctrl+Z,
  Ctrl+Space completion, and Esc cancellation. State inspection exposes
  bounded counters without inventing a parallel event taxonomy; successful
  submission uses the existing `text.submitted` event.
- `docs/progress_matrix.md` now accounts for the completed AGT-006, AGT-007,
  and AGT-008 rows, narrows AGT-003 to four remaining stable widget types, and
  records the optional adapter seam under AGT-022. Composer history/draft are
  declared sensitive, but actual snapshot persistence remains correctly gated
  on missing file 13; approval/control/security formats remain gated on files
  10 and 14.
- Coverage includes registry bounds, templates, multiline grapheme editing,
  history and scratch restoration, undo/redo, strict paste rejection/marking,
  cancellable and timed-out completion, highlighting, lifecycle commands,
  profile/schema construction, managed suspension, and pending-draft
  preservation. Final gates: warning-clean `scripts/build.sh`; 1180/1180
  CTest; 1227 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over 156 package files;
  byte compilation; generated-schema drift check; and clean
  `git diff --check`. Next: implement the locally specified
  `agent-tool-inspector` (AVUI-AGT-013), reusing the generic bounded streaming
  chain and leaving capability-checked cancel/retry gated where required.

### M4k-74 — composed declarative dashboard gallery (COMPLETE example-quality correction; 1180 CTest / 1227 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- Supersedes the simplistic declarative-gallery description in M4k-65. The
  six dashboards are no longer one-provider/table demonstrations: they now
  compose 20 independent bounded command or command-stream providers through
  21 live bindings and 22 application models. Every dashboard has at least
  three providers, at least two provider-backed visible data surfaces, and a
  nested multi-container layout.
- `process_monitor.yaml` combines `ps`, a `/proc/meminfo` JSON metric, and
  `who` into a process Table, scalar-backed memory ProgressBar, and keyed
  session ListView. `disk_usage.yaml` combines `df`, `du`, `findmnt`, and an
  `os.statvfs` metric into two Tables, a mount ListView, and a ProgressBar.
  `git_activity.yaml` combines log/status/branch commands into two Tables and
  a branch ListView alongside an interactive repository TreeView.
- `environment_browser.yaml` composes `env`, `locale`, `uname`, and a PATH
  reader into three Tables and an ordered keyed ListView.
  `user_accounts.yaml` composes passwd/group NSS queries with `who` into two
  Tables and a session ListView. `live_stream.yaml` runs three concurrent
  finite JSONL processes and demonstrates bounded append, upsert, provider
  fan-out, a scalar ProgressBar, and a stream-model-backed following TextView.
- All process execution remains argv-only and explicitly bounded by timeout,
  freshness, output, provider-buffer, model-buffer, and/or binding-queue
  limits as applicable. The actual commands were smoke-run and returned data.
  Each full dashboard also completed a native interactive 120×30 PTY run,
  populated through the ordinary provider/runtime path, accepted `Ctrl+X`,
  and shut down cleanly.
- `python/tests/test_examples.py` now makes the gallery quality measurable:
  it rejects fewer than three providers per dashboard, undisplayed providers,
  unbounded/malformed command declarations, fewer than two visible
  provider-backed models, shallow/single-container layouts, insufficient data
  widget diversity, and loss of the gallery-wide command/widget coverage.
  `examples/README.md` documents each source set and composition; the
  AVUI-CLI-015 evidence in `docs/progress_matrix.md` records the current
  hand-authored gallery rather than its earlier minimal form.
- Final gates: warning-clean native build; 1180/1180 CTest; 1227 Python tests
  passed with the existing 3 ConPTY and 2 Job Object native-Windows skips;
  repository Ruff; strict mypy over 156 package files; Python/package/example
  byte compilation; generated-schema drift and diff checks. Next: resume the
  already-audited `agent-tool-inspector` implementation (AVUI-AGT-013) with
  the transcript trace-ID prerequisite already committed; do not invent the
  capability/approval policy owned by missing files 10 and 14.

### M4k-75 — bounded `agent-tool-inspector` (COMPLETE AVUI-AGT-013/021; AVUI-AGT-003/022 PARTIAL; 1187 CTest / 1232 Python tests green with 5 native-Windows skips; M6 PARTIAL)

- C++ and Python now expose matching `AgentToolInspectorModel`,
  `AgentToolInspectorStream`, and `AgentToolInspector` APIs under the stable
  `agent-tool-inspector` registration. The generated profile matrix admits it
  only in `agent-repl` and `trusted`; both registry construction and the C++
  declarative host are tested. Table 10.1 now has three implemented profile
  types and three remaining (`approval-dialog`, `diff-review`, `agent-graph`).
- Each retained call has a stable call ID, tool name, canonical
  `command:<registered-name>` address, arguments redacted before storage,
  RUNNING/SUCCEEDED/FAILED/CANCELLED state, monotonic start/end duration,
  independently bounded sanitized stdout/stderr/result detail, preview and
  truncation/drop metadata, a display-safe error digest, and a trace ID shared
  with transcript tool blocks and future audit records. Empty values render as
  `(empty)` while redacted values retain an explicit redaction marker and
  inspection boolean; raw secrets never enter the model.
- The widget is an ordinary `DataWidget` composed from the existing virtualized
  `Table` and bounded `TextView`. The table presents all required summary
  fields; the independently scrollable detail area shows the selected call's
  retained bounded content. A 250 ms scheduler tick updates only live monotonic
  duration projections. Empty/unavailable/error presentation uses the shared
  data-widget state machine and suppresses child painting. A committed
  `m4_agent_tool_inspector.jsonl` headless golden covers all four statuses,
  redacted and empty fields, trace IDs, duration, and open detail rendering.
- Tool lifecycle input has one normalized structured-event shape and no private
  fast path. `AgentToolInspectorStream` feeds the generic bounded
  `EventStreamAdapter` with `sequence` ordering, then drains bounded batches
  into the model. Event `kind` is one of `started`, `stdout`, `stderr`,
  `result`, `succeeded`, `failed`, or `cancelled`; every event carries
  `call_id`, and `started` additionally carries `tool_name`,
  `command_address`, `arguments`, `trace_id`, and `monotonic_ms`. Terminal
  events carry `monotonic_ms`; output events carry `text`. Adapter overflow,
  malformed input, sequence gaps/missing records, and late drops remain
  counted, inspected, and visibly materialized as a synthetic stream-loss row.
- `tool.cancel` and `tool.retry` are ordinary semantic commands. A new
  runtime-only `ToolActionService` seam is injectable through direct
  `WidgetTree` construction and `RuntimeHostConfig` (and through Python's
  `WidgetTreeConfig`). It owns real scope cancellation, retry routing, and the
  effective capability/approval policy. Command enablement calls `can_cancel`
  or `can_retry`, and the handler rechecks immediately before action. With no
  service or grant the command is disabled/fails closed. This completes the
  locally specifiable inspector behavior without inventing the grant and audit
  formats owned by missing files 10 and 14.
- `docs/progress_matrix.md` records AVUI-AGT-013 and AVUI-AGT-021 complete,
  narrows AVUI-AGT-003 to three remaining stable widgets, and retains
  AVUI-AGT-022 partial only for package/plugin discovery and trust enforcement.
  Tests cover bounds, redaction-before-recording, legal transitions, monotonic
  duration, whole-call eviction, generic adapter gaps and flood accounting,
  host capability rechecks, ordinary command lifecycle, registry/profile
  gating, declarative host construction, composed detail presentation, and the
  headless golden. Final gates: warning-clean native build; 1187/1187 CTest;
  1232 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; Ruff over project-owned Python; strict mypy over 157
  package files; package/test/example byte compilation; generated-schema drift
  and diff checks. Next dependency-first slice: implement the bounded
  `diff-review` (AVUI-AGT-014) presentation and review commands while keeping
  actual approved-apply routing behind the same host capability/approval seam
  until files 10 and 14 define policy.

### M4k-76 — bounded `agent-diff-view` (COMPLETE AVUI-AGT-014; AVUI-AGT-003 PARTIAL; 1195 CTest / 1237 Python tests green with 5 native-Windows skips; M6 PARTIAL)

- C++ and Python now expose matching `AgentDiffModel`, `AgentDiffViewConfig`,
  `AgentDiffView`, `DiffReviewRequest`, and `DiffReviewActionService` APIs
  under the specification's exact stable registration `agent-diff-view`.
  This corrects the informal `diff-review`/`approval-dialog` wording in the
  previous historical handoff: the two Table 10.1 types still outstanding are
  exactly `agent-approval` and `agent-graph`. The generated profile matrix
  admits the new type only in `agent-repl` and `trusted`; closed schema,
  registry/factory, focus metadata, construction-plan, and real C++
  declarative-host coverage are wired, with bindable `mode` restricted to
  `inline` or `side-by-side`.
- The unified-diff models are one-pass and caller-source-owning. They retain
  configured maxima for hunks, body lines, total bytes, and per-line bytes;
  sanitize before presentation; preserve old/new paths, hunk ranges, actual
  old/new line numbers, and stable hunk IDs; hard-truncate on grapheme
  boundaries; and expose every dropped hunk, dropped line, truncated line,
  retained byte, and revision counter. Python iterates the source without a
  proportional `splitlines()` list. Truncated/incomplete models can still be
  reviewed or rejected but can never enable apply.
- Rendering composes ordinary `TextView` panes. `TextView` gained a generic
  runtime-only semantic-decoration seam over stable line IDs: bounded
  `line-<class>` styles plus exact grapheme-domain `span-<part>` ranges, with
  validation, stale-line pruning, dynamic style-part discovery, paint merging,
  and inspection counters in both realizations. The diff computes common
  grapheme prefix/suffix changed spans with no syntax grammar dependency.
  Inline mode presents added/removed/context/metadata/fold classes; side mode
  aligns consecutive remove/add groups into equal row counts with independent
  old/new numbering.
- Large-diff projection has independent hard bounds. At most three hunks and
  4,096 rows are materialized by default; the folding helper itself is capped,
  not only the final `TextBuffer`, so an enormous retained hunk cannot create a
  proportional temporary projection. Long context runs retain configured
  leading/trailing context around a visible folded-count row, while navigation
  and the textual `hunk N/M` remain hunk-index based. The internal panes do not
  mount their own TextView input/command handlers: the parent owns vertical
  line/page scroll, keeping side panes synchronized and change rows aligned.
- `diff.hunk.next`, `diff.hunk.previous`, `diff.mode.toggle`,
  `diff.scroll.line`, `diff.scroll.page`, `diff.apply`, and `diff.reject` are
  ordinary semantic commands. The apply/reject service is runtime-only and is
  injectable through `WidgetTree`, C++ `RuntimeHostConfig`, and Python
  `WidgetTreeConfig`. It explicitly owns capability checks, raising the
  ordinary approval overlay, and any eventual mutation. Enablement consults
  `can_apply`/`can_reject`, handlers recheck immediately, and absence denies.
  The request carries the exact bounded normalized preview used by the widget;
  the widget itself has no filesystem API and inspection reports
  `filesystem_read_only: true`.
- Tests cover paths/ranges/numbering, syntax-agnostic changed spans, exact
  retention/drop state, a 100-hunk virtualization corpus, bounded folding,
  both layouts, aligned rows, synchronized scrolling, hunk position,
  capability rechecks, approval-only requests, registration/profile/schema,
  direct tree and declarative-host construction, accessibility/inspection,
  and the committed `m4_agent_diff_view.jsonl` two-frame styled golden for
  inline and side-by-side rendering. Final gates: warning-clean native build;
  1195/1195 CTest; 1237 Python tests passed with the existing 3 ConPTY and 2
  Job Object native-Windows skips; repository Ruff; strict mypy over 158
  package files; package byte compilation; generated-schema drift and clean
  diff checks. `docs/progress_matrix.md` marks AVUI-AGT-014 done and narrows
  AVUI-AGT-003 to the two exact remaining types. Next ungated slice:
  implement `agent-graph` (AVUI-AGT-015) from the existing tree/model/tag/
  selection primitives; keep `agent-approval` gated on missing files 10/14.

### M4k-77 — bounded agent/task graph (COMPLETE AVUI-AGT-015; AVUI-AGT-003 PARTIAL; 1202 CTest / 1242 Python tests green with 5 native-Windows skips; M6 PARTIAL)

- C++ and Python now expose matching `AgentGraphConfig`, `AgentGraphNode`,
  `AgentGraphModel`, `AgentTaskActionService`, and `AgentGraph` APIs under the
  exact stable registration `agent-graph`. It is focusable, has a closed empty
  declarative schema, is admitted only by `agent-repl` and `trusted`, and is
  constructed by the real C++ declarative host. The generated profile
  artifacts and both typed registries are synchronized. Table 10.1 now has
  only `agent-approval` outstanding, correctly gated on the missing approval,
  control, and security specifications.
- The retained model is explicitly bounded: 10,000 nodes, 100,000 combined
  dependency/delegation edges, 64 KiB per node, and 16 MiB total by default,
  with closed hard maxima. It validates stable IDs, parent existence,
  dependency existence and acyclicity, legal terminal-state transitions, and
  byte/edge accounting before mutation. It exposes all six closed states with
  non-color markers (`[ ]`, `[>]`, `[?]`, `[+]`, `[!]`, `[-]`), monotonic
  duration, rejection counters, and deterministic inspection. Removing a
  node atomically repairs surviving dependency references.
- `TreeModel::update_node` and Python `TreeModel.update_node` now update values
  in place while preserving stable key, parent/child order, cursor identity,
  and observers. The graph projects its delegation hierarchy into the ordinary
  virtualized `TreeView`; dependency edges remain visible as arrow annotations.
  A bounded `TextView` detail pane shows state, kind, duration, origin,
  delegation, dependencies, transcript link, approval ID, tags, and retained
  detail. The graph is one traversal stop: arrows/page keys navigate internally,
  Enter focuses the detail document, and Esc returns to the graph.
- `task.cancel`, `task.retry`, `task.log.open`, and `task.approval.open` use a
  runtime-only host action service. Enablement and execution both check current
  state and capability, so stale grants fail closed. Navigation, branch,
  selection, and detail operations are ordinary semantic `task.*` commands
  and are included in declarative reference validation.
- Every retained node also owns a collapsed mounted logical task target tagged
  with its node tags plus `task-state:<state>` and `task-kind:<kind>`. This
  deliberately reuses the shared `TagIndex`, `SelectionManager`, and
  `GroupOperations`: a frozen `task-state:failed` selection can batch retry,
  while each target is rechecked and accounted as applied, skipped, or failed.
  There is no graph-private selector or batch-command mechanism.
- The committed `m4_agent_graph.jsonl` two-frame golden renders a coordinator,
  all six states, delegation connectors, dependency arrows, and changing detail
  selection. `examples/python/agent_task_graph.py` is a substantive public-API
  consumer: it renders a nine-node graph through the headless frame pipeline,
  navigates semantically, freezes failed targets by tag, and demonstrates a
  host-policy batch result with one retry applied and one denied target skipped.
  The examples README now documents six Python and two C++ library programs in
  addition to the six multi-provider declarative dashboards.
- Implementation landed in three dependency-ordered commits:
  `702142c` (stable tree value updates), `94d9e14` (native graph), and
  `a133dd7` (Python parity, registration, golden, and example). Final gates:
  warning-clean native build; 1202/1202 CTest; 1242 Python tests passed with
  the existing 3 ConPTY and 2 Job Object native-Windows skips; repository
  Ruff; strict mypy over 159 package files; package/test/example byte
  compilation; generated-schema drift and clean diff checks. Next practical
  ungated work is native-platform CI proof, especially the Windows conditional
  backend/process lanes under AVUI-PORT-001; do not invent `agent-approval` or
  missing control/persistence/security contracts.

### M4k-78 — exact optional-provider registry (COMPLETE AVUI-DAT-010; 1204 CTest / 1243 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- The core provider registry now contains exactly the ten mandatory Table 7.7
  implementations. C++ and Python no longer advertise `http` or
  `stream-socket` through throw-only/inert registrations. Those stable names
  become declaratively valid only when an embedding supplies a concrete
  extension registration, matching their `optional-capability` applicability.
- C++ `config::declarative_catalog(widgets, providers)` snapshots the exact
  live widget and provider registries without invoking factories. Python's
  matching helper accepts either inert registration metadata or a live
  `ProviderRegistry`. The same snapshot can therefore govern stages 6–10 and
  the same live provider registry can govern runtime construction, eliminating
  validation/runtime registry drift.
- An end-to-end native regression registers a concrete test HTTP provider,
  passes it through registry/reference/semantic/security validation and inert
  construction with zero factory calls, then injects that exact registry into
  the live provider graph and proves one acquisition/sample. Shared
  conformance expectations now treat an absent HTTP extension as an
  unregistered type; the cross-stage profile-override fixture uses a real core
  command provider under the restricted profile instead of relying on an
  absent extension.
- `docs/progress_matrix.md` now describes AVUI-DAT-010 as the full provider
  applicability matrix and records the optional-extension rule. It also records
  the owner's explicit decision to defer CI work; the implementation queue no
  longer selects platform CI as the next slice.
- The foundational correction landed as `0b94555`. Final local gates after the
  integration/conformance follow-up: warning-clean native build; 1204/1204
  CTest; 1243 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over 159 package files;
  package/test/example byte compilation; generated-schema drift and clean diff
  checks. Next product slice: implement the ungated search, visible enablement,
  and typed-argument portions of AVUI-AGT-023 while leaving approval/audit
  routing spec-gated on files 10/13/14.

### M4k-79 — explainable palette enablement foundation (AVUI-AGT-023 PARTIAL; M4 ACTIVE)

- C++ and Python command registries now expose matching immutable
  `EnablementResult` queries. The query never invokes a handler and returns a
  stable display reason for unresolved aliases/unregistered commands, missing
  handlers, wrong focus scope, predicate denial, or an enablement-check
  failure. Handlers may supply a context-sensitive disabled-reason callback,
  allowing the host policy that owns a capability check to explain it without
  moving authority into the palette.
- The ordinary Select/Menu/CommandPalette choice substrate consumes that exact
  query once per row and presents the returned reason in both painted and
  accessibility output. Explicit model reasons remain an intentional override.
  Tests prove predicates run but handlers do not, precedence still falls
  through to later enabled handlers, scope mismatch is distinguished from
  policy denial, and a palette/menu row shows the host-supplied reason.
- The command metadata list now has a read-only enumeration seam for the next
  dependency: generating the unified operations catalog without duplicating
  command registration state. Focused native command/choice tests and 19
  focused Python tests pass; focused Ruff and strict mypy are clean, and the
  warning-clean native target builds. Next within this milestone: project
  command/provider/widget records through the shared predicate matcher, then
  add the typed argument-entry state before invocation.

### M4k-80 — unified cross-object operations catalog (AVUI-AGT-023 PARTIAL; M4 ACTIVE)

- C++ and Python now expose matching `OperationsPaletteCatalog`, options, and
  projection APIs. The catalog composes into an ordinary `KeyedListModel` (and
  therefore the existing `CommandPalette`) instead of introducing a second
  palette widget or a second query language. It has explicit recent-result and
  total-result bounds with closed hard maxima.
- One projection includes registered commands, declarative aliases, live
  providers, and mounted widgets. Synthetic `operation:command`,
  `operation:provider`, and `operation:widget` tags coexist with searchable
  object IDs/names, provider lifecycle tags, and widgets' actual typed tags and
  pseudo-states. Every query is compiled by the shared file-08 targeting
  predicate and returns its structured diagnostics on invalid input.
- Command rows carry the semantic command address, empty invocation arguments,
  typed argument-schema metadata, registration provenance, recent status, and
  the exact non-executing `EnablementResult`. Provider and widget rows expose
  lifecycle/presentation availability and an honest disabled reason while
  remaining discoverable. Successful command invocation updates a bounded,
  deduplicated newest-first recent slice through the ordinary command observer.
- Command registries gained read-only alias enumeration so the projection uses
  the same registration state as invocation. Focused C++ and Python catalog
  tests prove cross-object tag/ID/type filtering, aliases, provider state,
  widget provenance, capability reasons, typed argument metadata, invalid-query
  diagnostics, recent ordering, keyed-model population, and truncation.
  Warning-clean native compilation, focused Ruff, strict mypy, and both focused
  tests are green.
- Next product slice: add interactive typed argument entry and validation before
  invoking command records. Approval/audit behavior stays behind the host seams
  until files 10/13/14 define it. CI work is explicitly outside the current
  queue at the owner's request.

### M4k-81 — live operations palette and typed argument form (locally COMPLETE AVUI-AGT-023; 1207 CTest / 1246 Python tests green with 5 native-Windows skips; M4 ACTIVE)

- The ordinary C++ and Python `CommandPalette` now owns a bounded typed-
  argument entry state instead of invoking a typed command immediately. Its
  model accepts at most 64 typed fields; each value is capped at 16 KiB and the
  form at 64 KiB. Up/Down or Tab selects fields, text edits the active value,
  Space toggles booleans, Enter validates/submits, and Escape returns to search.
  The public set/submit/cancel API gives embedders the same path without
  synthesizing input events.
- All seven `ArgKind` values are parsed deterministically: strings remain raw
  text, integers/numbers/booleans/objects/arrays use exact JSON types, and
  `any` accepts one exact JSON value. Required fields and local parse errors are
  shown in the open form; the completed object then passes through
  `CommandRegistry::validate_invocation`/`validate_invocation` before the
  handler can run. A failed validation or command keeps the popup open.
- Sensitive arguments are never projected in clear text: paint and inspection
  use a fixed redaction marker, accessibility contains the same marker, the
  focused popup panel dynamically requests input-text journal redaction, and
  the existing command registry redacts the final `command.invoked` argument.
  Focused tests prove the handler still receives the original value while no
  inspection or journal record does.
- `OperationsPaletteBinding` connects a catalog to the ordinary palette's
  filter property. Bound palettes declare their keyed model pre-filtered, so a
  query such as `operation:command`, `#metrics`, `user:critical`, or
  `type:Label` is evaluated only by the shared file-08 predicate core rather
  than being incorrectly filtered a second time as a label substring. Binding
  refresh is automatic on filter mutation and immediately before every open,
  so recent commands plus provider/widget state cannot remain stale between
  palette uses; it also exposes the last structured query diagnostics.
  Binding construction is rollback-safe in both runtimes: if initial context
  acquisition or projection fails, the filter observer, refresh callback, and
  pre-filtered mode are removed before the exception escapes, leaving the
  palette reusable and no callback pointing at a failed binding.
- Alias projection now resolves bounded chains without executing target
  resolvers, publishes the final semantic argument schema, and merges inner-to-
  outer fixed defaults exactly like invocation; the argument form therefore
  validates alias commands honestly. Tests cover automatic live re-projection,
  invalid-query empty state, fixed alias defaults, all cross-object selectors,
  recent ordering, typed parsing/error retention, boolean interaction,
  sensitive journal/paint/inspection redaction, and successful invocation.
- Final local gates: warning-clean native build; 1207/1207 CTest; 1246 Python
  tests passed with the existing 3 ConPTY and 2 Job Object native-Windows
  skips; repository Ruff; strict mypy over 160 package files; package/test/
  example byte compilation; generated-schema drift and diff checks. The local
  AVUI-AGT-023 work is complete. Declared-capability metadata/search and actual
  approval/audit routing remain spec-gated by missing files 10/13/14, so the
  matrix remains Partial. Next product work is a fresh audit of remaining
  locally specified runtime/CLI gaps. CI remains outside the work queue at the
  owner's request.

### M4k-82 — operations-palette consumer example and remaining-CLI audit (COMPLETE example; M4 PARTIAL / SPEC-GATED)

- Re-audited every remaining partial CLI/runtime row against files 07 and 09.
  There is no honest self-contained command left to implement from the
  available contracts: `config migrate` has no second schema revision or
  transform/destination contract; `reload` depends on the missing control
  endpoint and instance-state protocol; record/replay depends on file 13's
  persisted display-list format and header; and complete panic/safe-mode
  recovery depends on the crash-report summary/redaction and diagnostic-export
  contracts. Do not add flag-only shells, identity migrations, ad-hoc state
  discovery, or private recording formats. CI remains explicitly deferred by
  the owner.
- Added `examples/python/operations_palette.py`, a substantive standalone
  consumer of the public API. It composes a live `CommandRegistry`, alias,
  enabled and capability-denied handlers, two READY providers, tagged mounted
  widgets, the shared-query `OperationsPaletteCatalog`, and
  `OperationsPaletteBinding`. It demonstrates command/provider/widget
  projections, exact disabled reasons, alias defaults, the typed form in a
  deterministic headless paint, sensitive input-journal/inspection/render
  redaction, successful invocation, and recent-action ordering without
  printing the raw secret.
- `examples/README.md` and `docs/progress_matrix.md` now list seven Python and
  two C++ library consumers and describe the new composition. The M4 milestone
  is marked Partial/spec-gated rather than Active with a nonexistent local CLI
  queue. Current practical work is product-local hardening and substantial
  runnable examples until one of the missing owning specifications arrives;
  no CI work is selected.
- Verification: the standalone example succeeds; the four example/gallery
  regression tests pass; repository Ruff passes; strict mypy passes over the
  160 package files plus the new consumer; package/test/example byte
  compilation, generated-schema drift, and diff checks are clean.

### M4k-83 — worker-backed Table sorting audit (COMPLETE locally; AVUI-WID-019; M4 PARTIAL / SPEC-GATED)

- A requirement-level audit found that mounted Table sorting was merely posted
  to provider lane 2 and still executed `stable_sort`/`list.sort` on the UI
  writer. That contradicted AVUI-WID-019 and the 100,000-row worked example,
  both of which require index computation in a worker while interaction remains
  live. This was a real implementation gap even though the grouped matrix row
  had been marked Done.
- C++ and Python Tables now copy only the requested sort-key values and source
  indices into an immutable snapshot, submit stable multi-key ordering to one
  process-shared bounded worker, and return the candidate index through a
  uniquely keyed provider-lane completion. Generation checks discard stale
  results after replacement, a subsequent filter/sort, or detach; successful
  completion reconciles cursor/selection identity and completes correlated
  commands on the writer.
- Embedders and deterministic tests can inject a bounded executor before mount.
  Saturation is a visible, inspectable `sort_error`: the requested descriptors
  are cleared, the current unsorted/filtered index is retained, a diagnostic is
  emitted, and CPU-heavy work is never run inline as a fallback. The public
  setter returns failure and `table.sort` reports the worker-busy reason rather
  than mislabeling it as an invalid column. The header renders `SORT ERROR`;
  unmounted inert-library Tables keep their synchronous deterministic behavior
  because no UI writer exists yet.
- Native and Python regression tests block the injected worker, prove an
  independent writer message still runs while `sorting_active` remains true,
  release the worker and verify stable output, and separately fill the worker
  queue to prove saturation preserves the unsorted index. Existing sort/event/
  accessibility/command tests now wait for actual asynchronous completion.
- Final verification is green: warning-clean native build; 17 focused C++ Table
  tests; 20 focused Python Table tests; 1209/1209 CTest; 1248 Python tests passed
  with the existing 3 ConPTY and 2 Job Object native-Windows skips; repository
  Ruff; strict mypy over all 160 package files and the changed Table tests;
  package/test/example byte compilation; generated-schema drift; changed-hunk
  C++ formatting; and diff checks. A separate all-examples mypy probe still
  finds the pre-existing `examples/python/tag_queries.py` protocol mismatch;
  this slice did not alter that unrelated example. CI files and workflows
  remain untouched at the owner's explicit request.

### M4k-84 — complete reduced-motion runtime projection (COMPLETE locally; AVUI-TXT-007; M4 PARTIAL / SPEC-GATED)

- A requirement-level audit found a second grouped-matrix contradiction:
  marquee and indeterminate progress had reduced-motion presentations, but the
  scheduler preference never reached style resolution or the production
  pipeline's `LayoutContext`. Blink therefore remained active, generic
  marquee overflow used moving semantics, and already-mounted animations did
  not restart after a preference edge.
- C++ and Python schedulers now expose removable reduced-motion observers and
  emit only actual boolean edges. WidgetTree owns the runtime subscription,
  synchronizes StyleEngine plus FramePipeline, notifies every mounted widget
  on the single writer, and removes the observer during teardown. Label and
  ProgressBar use that notification to cancel or re-arm their existing visual
  timers immediately; ordinary non-visual repeating timers are unaffected.
- StyleEngine strips blink from resolved base styles, named parts, and state
  indicators while reduced motion is enabled, invalidating its cache on each
  preference edge. FramePipeline passes the preference into every production
  layout settle context and promotes full damage when it changes, so marquee
  overflow records and presentation switch to static ellipsis without a
  separate caller path. No transition subsystem exists today; a future one
  must consult this same preference before scheduling ticks.
- Regression coverage now proves observer edge/detach behavior, cache
  invalidation and blink restoration, pipeline marquee decisions, WidgetTree
  propagation/teardown, and immediate Label/ProgressBar timer stop/restart in
  both runtimes. The previously noted `examples/python/tag_queries.py` strict-
  typing mismatch is also fixed by implementing the complete leaf
  `TaggableNode` protocol. Final local gates: warning-clean native build;
  1213/1213 CTest; 1251 Python tests passed with the existing 3 ConPTY and 2
  Job Object native-Windows skips; repository Ruff; strict mypy over all 160
  package files plus every Python library example; package/test/example byte
  compilation; generated-schema drift; standalone tag-query execution; and
  diff checks. CI remains explicitly untouched.

### M4k-85 — dependency-driven derived tags (COMPLETE optional capability; AVUI-TAG-006; M4 PARTIAL / SPEC-GATED)

- C++ and Python `Widget` now expose the optional AVUI-TAG-006 capability.
  A registered normalized tag is the derivation's stable name, retains the
  registering `config`/`code`/`theme`/`plugin` provenance, declares at least
  one existing reactive property, and receives an object containing only
  those declared property values. Unknown, empty, duplicate, and directly
  pre-assigned registrations fail before installing observers.
- Registration evaluates once, then installs observers only on the declared
  properties. Equal assignments, unrelated properties, and predicate-stable
  changes do not churn the live tag index; a membership edge updates the
  widget assignment, mounted `TagIndex`, style cache, and repaint request in
  the same single-writer step. Direct assignment or removal of the registered
  derived tag throws the typed `DerivedTagReadOnly` error.
- Widget inspection now reports each derivation's tag, provenance, exact
  dependency list, active state, evaluation/failure counts, and last error.
  Recomputations run only on the coordinator's successful post-observer
  invalidation edge, so an ordinary observer fault that rolls a property back
  cannot strand inconsistent derived membership; a later derivation fault is
  contained, recorded as a fixed non-disclosing error code, and fails
  membership closed. C++/Python integration
  tests cover initial evaluation, registration validation, dependency-only
  recomputation, observer rollback, index generation behavior, both membership
  edges, and read-only enforcement.
- `examples/python/tag_queries.py` is no longer a detached leaf-protocol mock.
  It builds a real `WidgetTree`, mounts multiple typed/tagged widgets, reuses
  compiled selectors through the live query planner, drives a reactive load
  property across a derived `health:hot` threshold, and prints the changing
  indexed matches and inspection record. The examples README documents this
  expanded public-API scenario.
- Final local verification is green: warning-clean native build; 1215/1215
  CTest; 1253 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over all 160 package
  files plus all seven Python library examples (167 sources total);
  package/test/example/script byte compilation; generated-schema drift;
  standalone tag-query execution; and diff checks. CI remains explicitly
  untouched.

### M6a-1 — application-owned View lifecycle registry (COMPLETE locally; AVUI-RUN-027/028/043; M6 PARTIAL)

- A requirement-level audit found that the progress matrix marked the grouped
  lifecycle row complete even though neither runtime owned a View registry or
  View lifecycle machine. `Application` now constructs and owns one registry
  in both realizations; its mode is fixed after the first View is registered.
- The default in-process profile exposes exactly `ACTIVE`, `INACTIVE`, and
  `TERMINATED`. The opt-in isolation/warmth profile implements the exact
  six-state matrix, typed illegal-edge failures, two-step activation through
  `AVAILABLE`, guarded monotonic WIP deadlines with a configurable bounded
  60-second default, and zero-or-one active View enforcement.
- Switching from View A to B commits both state changes before any observer is
  called and requests exactly one full-damage repaint. Every real transition
  emits `view.state.changed` in the Application sequence domain; all specified
  named `view.*` events are registered, payload state names remain uppercase,
  targets use canonical `avui://app/.../view/...` addresses, observer failures
  are contained/counted, and event/transition histories are bounded.
- The arbiter-side registry retains an exact bounded JSON model per View
  (1 MiB, depth 64, 100,000 nodes, finite numbers only). Focus, scroll,
  selection, filter, and other serializable state survives atomic switches,
  WIP failure, and worker-death projection. A worker death transitions the
  View to `UNAVAILABLE`, marks the projection stale, preserves the retained
  model, and emits `view.worker.died`. Inspection exposes lifecycle,
  availability, rendering/update/worker projections, retained state, WIP
  deadline/reason, removal state, bounded history, and counters.
- `RuntimeSession` binds the registry's full-damage sink and applies deferred
  `TERMINATED` removals only after a successful frame boundary, including the
  first frame and the mandatory repaired frame after resume. Application
  shutdown terminates and removes any registered Views during ordered cleanup.
- Added `examples/python/view_lifecycle.py`, a standalone public-API scenario
  that warms two Views, performs an atomic switch, drives a WIP timeout,
  simulates worker death, and prints preserved interaction state, inspection,
  repaint accounting, and lifecycle events. The gallery now contains eight
  Python and two C++ library examples in addition to six composed declarative
  dashboards.
- Corrected `docs/progress_matrix.md`: AVUI-RUN-027/028 and AVUI-RUN-043 are
  now evidenced individually; RUN-043 correctly tracks runtime-side View state
  preservation rather than unrelated diagnostic redaction. AVUI-RUN-017 is
  Partial because the lifecycle/death-projection end exists, while real
  spawn-equivalent workers, redirected stdio/no-terminal-handle enforcement,
  heartbeat termination, parent-death handling, and bounded restart backoff
  remain the next implementation slice.
- Final local verification is green: warning-clean native build; 1221/1221
  CTest; 1261 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over 169 package/example
  sources; package/test/example/script byte compilation; generated-schema
  drift; standalone View-lifecycle execution; terminal-dependency grep; and
  diff checks. CI files and workflows remain untouched at the owner's explicit
  request.

### M6a-2 — bounded Schema 4.1 envelope and delivery queues (COMPLETE foundation; AVUI-RUN-018/022; M6 PARTIAL)

- The worker-supervisor audit established that heartbeat traffic cannot use an
  ad-hoc pipe protocol: every isolation path is required to use Schema 4.1.
  Contrary to the old grouped matrix row, file 03 specifies the envelope and
  its bounds completely, so the codec is an actionable supervisor prerequisite
  rather than blocked on a missing language API chapter.
- C++ and Python now expose the complete stable message-type registry and the
  exact `uint32 big-endian length || flags || type || payload` format. Encoders
  enforce the configured frame limit and reserved-bit rule. Stateful decoders
  consume arbitrary chunk boundaries while retaining at most one configured
  frame, reject invalid/oversize lengths before allocating a body, preserve the
  negotiated compression bit, and become terminal only for unrecoverable
  framing failures.
- Reserved flags and unknown framed types are dropped and counted as
  recoverable errors without losing the next valid frame. Fixed
  schema-versioned `ERROR` replies disclose only transport/error classes;
  oversize and malformed counters are inspectable. The live connection will
  own actual reply enqueueing and supervised teardown.
- The selected safe payload codec is exact bounded JSON: payloads must be
  objects with a non-empty family `$schema`, finite JSON values, int64/uint64
  integers, at most 64 levels and 100,000 nodes, and a caller-supplied byte
  bound. Malformed, scalar, non-JSON, non-finite, and excessive inputs fail
  closed; no pickle/native-object/code-carrying path is introduced.
- Per-direction delivery queues default to the specified 256 messages and are
  configurable within a hard capacity bound. Compatible keyed record batches
  append-concatenate and scalar updates use last-value-wins before saturation;
  otherwise producers receive and count explicit backpressure. There is no
  silent drop path, and all accepted/coalesced/backpressure/drop counters are
  exposed.
- Conformance tests round-trip all 16 message codes under chunk sizes 1..19,
  prove recoverable-error resynchronization, oversize-before-allocation fatal
  handling, exact versioned JSON rejection, safe `ERROR` projection, and queue
  coalescing/backpressure in both runtimes. Final local gates: warning-clean
  full native build; 1226/1226 CTest; 1266 Python tests passed with the existing
  3 ConPTY and 2 Job Object native-Windows skips; repository Ruff; strict mypy
  over 170 package/example sources; byte compilation; generated-schema drift;
  terminal-boundary and diff checks. CI remains explicitly untouched.

### M6a-3 — strict HELLO/WELCOME negotiation (COMPLETE AVUI-RUN-019/020; M6 PARTIAL)

- C++ and Python now share typed protocol versions, peer roles
  (`view-worker`, `provider-worker`, `host-client`), safe payload-codec names,
  HELLO/WELCOME records, handshake configuration, and typed failure classes.
  Each payload has an exact closed field set and its own `$schema` identifier;
  identities, pid, capabilities, run/theme fields, and nested view/config
  objects are type-, count-, byte-, and JSON-structure-bounded.
- Negotiation rejects a protocol-major mismatch and a missing common safe
  codec before accepting the peer. The selected protocol minor is the lower
  endpoint value; capabilities carry declared introduction minors and are
  enabled only when both peers advertise them and the negotiated minor can
  support them. Codec capability and optional zstd availability are recorded
  explicitly in WELCOME rather than inferred.
- AVUI currently selects the exact bounded JSON codec already implemented in
  M6a-2. This satisfies the safe serialization requirement without adding a
  pickle/native-object/code-carrying path. MessagePack and CBOR remain
  recognized wire names for future compatibility, but runtime configuration
  rejects them until concrete bounded codecs exist.
- Round-trip tests cover strict closed HELLO/WELCOME schemas, role/identity,
  run/view/config/theme projection, JSON codec selection, lower-minor feature
  disabling, major mismatch, no-common-codec rejection, and typed error codes
  in both runtimes. Final local gates: warning-clean native build; 1228/1228
  CTest; 1268 Python tests passed with the existing 3 ConPTY and 2 Job Object
  native-Windows skips; repository Ruff; strict mypy over 170 package/example
  sources; byte compilation; generated-schema drift; terminal-boundary and
  diff checks. CI remains explicitly untouched.

### M6a-4 — deterministic isolated-View worker supervisor (COMPLETE coordinator; AVUI-RUN-023 DONE; AVUI-RUN-017 PARTIAL; M6 PARTIAL)

- C++ and Python now expose matching `ViewWorkerSupervisor` coordinators over
  explicit injected transport/spawner contracts. Configuration bounds worker
  identity, argv, cwd, environment, handshake context, timing, and restart
  policy before spawn. Transport callbacks must be posted later onto the
  runtime writer, while transport teardown joins or invalidates callback
  sources before returning.
- A worker enters View `WIP` while starting and must send HELLO before any
  other traffic. Role, peer identity, and reported pid must match the concrete
  transport; successful negotiation sends WELCOME, completes the View as
  `AVAILABLE`, and arms the heartbeat. Malformed/pre-handshake traffic,
  protocol incompatibility, outbound backpressure, and thrown transport writes
  all fail closed.
- Liveness uses the normative 5-second PING/PONG default and terminates after
  two missed periods. Exact nonces reject future/mismatched replies while a
  stale reply still proves liveness without clearing the newest outstanding
  ping. A matching reply resets the crash-loop restart chain.
- Unexpected exit and fatal framing transition the retained View to
  `UNAVAILABLE` with stale projection and schedule monotonic exponential
  restart from 100 ms, doubling to a 30-second cap, with at most eight attempts
  by default. Recoverable decoder faults receive the fixed safe Schema 4.1
  ERROR reply. An exit watchdog prevents a missing callback from stranding the
  supervisor in teardown.
- Deliberate shutdown sends schema-versioned CONTROL, waits the configured
  grace, requests termination, waits once more, then force-kills without
  restart. Supervisor destruction/close cancels every timer and owns transport
  cleanup. Inspection reports status, pid/generation, handshake, heartbeat
  age/misses, restart bounds/deadline, and the fixed last-failure class.
- Six mirrored deterministic tests cover strict handshake/inspection, exact
  heartbeat death and restart timing, strict restart exhaustion, graceful
  escalation without restart, bad handshake/fatal framing, and thrown write
  failure. Final local gates: warning-clean native build; 1234/1234 CTest;
  1274 Python tests passed with the existing 3 ConPTY and 2 Job Object native-
  Windows skips; repository Ruff; strict mypy over 171 package/example
  sources; byte compilation; generated-schema drift; terminal-boundary and
  diff checks. CI files and workflows remain untouched at the owner's explicit
  request.
- AVUI-RUN-017 remains Partial. The next dependency-complete slice is the real
  platform process transport: spawn-equivalent creation, bounded framed byte
  I/O, redirected standard streams/no terminal handles, parent-death pipe EOF
  plus Linux `prctl` and Windows Job Object enforcement, callback delivery on
  the Application writer, and real-process teardown/restart tests.

### M6a-5 — real POSIX isolated-View process transport (COMPLETE POSIX; AVUI-RUN-017 PARTIAL; M6 PARTIAL)

- Both realizations now provide a concrete POSIX spawner/transport beneath the
  M6a-4 supervisor. C++ calls `posix_spawnp` directly; Python calls
  `os.posix_spawnp` through a single-threaded launcher that applies cwd and
  Linux parent-death policy before `execvpe`. Neither path uses fork from the
  multithreaded UI process.
- Each worker receives one private full-duplex Unix socket at fixed descriptor
  3. All traffic uses the exact bounded Schema 4.1 encoder/decoder and the
  configured 256-message outbound delivery queue. Dedicated reader, writer,
  and reaper threads never invoke supervisor code directly: frame, decoder-
  error, and exit callbacks enter the thread-safe Application queue and execute
  later on its writer. Runtime-queue rejection and socket failure kill the
  worker rather than silently dropping state.
- Spawn file actions redirect stdin, stdout, and stderr to `/dev/null`, create
  a fresh process group, apply cwd before exec, and close every descriptor
  above the single IPC allowlist entry. This prevents inherited terminal
  handles while preserving explicit argv/environment execution with no shell.
- The socket doubles as the parent-life channel: worker-side blocking
  `ViewWorkerChildConnection` helpers return EOF when the parent disappears.
  Linux helpers additionally arm `PR_SET_PDEATHSIG(SIGKILL)` and compare the
  post-prctl parent pid to close the startup race. Python's launcher guarantees
  this before the target exec; C++ workers initialize it when opening the AVUI
  child endpoint.
- Transport teardown shuts down the socket, terminates or kills the owned
  process group, reaps the child exactly once, wakes and joins reader/writer/
  waiter threads, and posts a typed exit. C++ supervisor callbacks now carry a
  weak lifetime token, making already-queued late transport callbacks inert
  after supervisor destruction rather than retaining a dangling pointer.
- Real child helpers in both languages prove HELLO/WELCOME across the actual
  socket, metric delivery, non-terminal standard streams, cwd application,
  CONTROL-driven clean exit, and no retained pid. Separate abrupt-parent
  harnesses call `_exit` to bypass destructors and prove the Linux worker is
  killed. Deterministic supervisor coverage also proves late callbacks are
  inert after destruction.
- Final local gates: warning-clean native build; 1237/1237 CTest; 1276 Python
  tests passed with the existing 3 ConPTY and 2 Job Object native-Windows
  skips; repository Ruff; strict mypy over 173 package/example sources; byte
  compilation; generated-schema drift; terminal-boundary and diff checks.
  CI files and workflows remain untouched at the owner's explicit request.
- AVUI-RUN-017 remains Partial only at the native transport layer: next add
  matching Windows suspended `CreateProcess` plus inherited-handle allowlist,
  `/dev/null` equivalents, kill-on-close Job Object ownership, bounded framed
  pipe I/O, writer-queue delivery, and real Windows-capable unit seams. Native
  Windows execution proof is deliberately not being pursued through CI now.

### M6a-6 — native Windows isolated-View process transport (COMPLETE AVUI-RUN-017; M6 PARTIAL)

- C++ and Python now expose matching Windows worker spawners beneath the
  M6a-4 supervisor. Both call suspended `CreateProcessW` with a mutable quoted
  command line, a case-insensitive UTF-16 environment block, explicit cwd,
  `CREATE_NO_WINDOW`, and no shell. The process is assigned to a
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job before its primary thread resumes.
- Each worker gets two one-way anonymous pipes for a full-duplex Schema 4.1
  channel. `PROC_THREAD_ATTRIBUTE_HANDLE_LIST` admits only the child read/write
  pipe ends and inheritable `NUL` standard handles; the parent ends, process,
  thread, Job, terminal, and unrelated handles never cross the boundary.
  Numeric child handles plus parent pid/View/peer identity are injected through
  reserved environment fields which callers cannot override, including under
  Windows' case-insensitive environment semantics.
- Native owned-process adapters implement bounded nonblocking parent reads with
  `PeekNamedPipe`/`ReadFile`, complete writes, typed waits/exit status, leader
  termination, whole-Job termination, and exactly-owned handle closure.
  Worker-side `WindowsViewWorkerChildConnection` endpoints validate inherited
  handles as pipes and provide the same blocking framed send/receive contract
  as POSIX.
- The shared Windows transport core has dedicated reader, writer, and waiter
  threads, the existing bounded outbound queue/decoder, runtime-writer lane-2
  callback delivery, queue-rejection fail-closed behavior, graceful leader
  termination followed by whole-Job escalation, and joined teardown. Pipe EOF
  kills a worker that abandoned its channel. Job termination is idempotent.
- The POSIX reaper and the new Windows reaper now both drain every
  kernel-buffered frame before posting exit, and frame/error/exit callbacks use
  the same provider lane so FIFO order is preserved. New real-POSIX and
  portable-Windows regressions prove a final metric written immediately before
  exit is observed before the supervisor reaches `Exhausted`.
- Portable injected-process tests cover Win32 handshake/chunking, WELCOME and
  CONTROL writes, final-frame ordering, leader-then-Job shutdown escalation,
  typed read states, argv/environment behavior, and ctypes ABI layouts. Native
  integration tests are conditionally available on Windows for both C++ and
  Python and exercise the real child endpoint, redirected non-terminal stdio,
  cwd (Python), metric delivery, and clean shutdown. The native C++ sources and
  portable helper pass strict `x86_64-w64-mingw32-g++-posix` syntax compilation.
- Final local gates: warning-clean native build; 1241/1241 CTest; 1282 Python
  tests passed with 6 native-Windows skips; repository Ruff; strict mypy;
  package/test/example/script byte compilation; generated-schema drift;
  terminal-boundary, unfinished-code, and diff checks. No CI or workflow file
  was touched, per the owner's explicit instruction.
- AVUI-RUN-017 is now complete in both realizations. The next self-contained M6
  slice is AVUI-RUN-021: revisioned `VM_FULL`/`VM_DELTA` arbitration and
  `VM_REQUEST(desync)` recovery over this completed connection. Native Windows
  execution in a Windows environment remains tracked as AVUI-PORT-001 evidence,
  not as missing transport implementation, and CI remains deferred.

### M6a-7 — revisioned isolated View-model transfer (COMPLETE AVUI-RUN-021; M6 PARTIAL / SPEC-GATED)

- C++ and Python now expose matching typed `IpcVmFull`, `IpcVmDelta`, and
  `IpcVmRequest` contracts with exact closed `avui.ipc.vm-*/v1` JSON schemas.
  View/component identities and uint64 revisions are bounded; delta lists are
  non-empty, structurally bounded exact JSON and admit only the seven specified
  `append`, `replace`, `upsert`, `evict`, `set`, `index`, and `meta` operation
  names. Full snapshots carry and verify a standard CRC32 over canonical compact
  UTF-8 JSON, with matching fixed cross-runtime vectors.
- The isolated-View supervisor is the revision arbiter. It accepts an
  authoritative full snapshot, then delivers a delta to ordinary consumers
  only when its `base_revision` exactly matches the synchronized component.
  Mismatched or out-of-order deltas and stale full snapshots are discarded,
  never reach observers, clear synchronization, and emit
  `VM_REQUEST(desync)`. A subsequent valid full snapshot is authoritative and
  restores delivery.
- Revision state is retained when a worker exits so the last accepted model
  remains identifiable while the View is stale. A successfully restarted
  worker receives one `VM_REQUEST(revive)` for every known component; runtime
  consumers can request the same refresh path explicitly for `resize`.
  Inspection reports each component revision/synchronization state plus bounded
  malformed-payload and desynchronization counters.
- Invalid schema, view identity, compression usage, operation, or CRC is a
  recoverable `InvalidPayload`: it is counted, answered with the fixed safe
  `ERROR` frame, not applied, and does not close an otherwise usable
  connection. Worker-originated `VM_REQUEST` is rejected under the same
  direction rule. Transport write failure still follows the supervisor's
  existing fail-closed behavior.
- Mirrored codec and supervisor tests cover all operation/request names,
  canonical CRC, strict schemas, full→delta revision advancement, stale delta
  rejection, lower-revision full recovery after desync, malformed CRC recovery
  followed by valid traffic, restart revive, manual resize refresh, inspection,
  and accepted-frame-only observer delivery.
- Final local verification is green: warning-clean native build; 1244/1244
  CTest; 1285 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all 174 package/example sources; package/test/example/script
  byte compilation; generated-schema drift; unfinished-code and diff checks.
  No CI or workflow file was touched, per the owner's explicit instruction.
- All locally specified M6 isolation requirements are now implemented. Keep
  completed capabilities exercised through substantial runnable examples and
  close concrete local defects. The remaining ABI/host/control/persistence/
  security work stays gated by missing files 10–14; CI remains deferred.

### M5b-8 — qualified-name custom-widget worker delegation (COMPLETE AVUI-WID-034; M5 PARTIAL / SPEC-GATED)

- C++ and Python applications now lazily own a bounded
  `WidgetWorkerFacility`; no executor thread starts during inert application
  construction. `WidgetTree` exposes the same facility to embedded consumers,
  and the C++ declarative runtime host wires the application-owned instance
  into its tree. Application shutdown closes owned workers deterministically.
- The registry seam is data-only and spawn-compatible. C++ registration uses a
  non-type template parameter that accepts a free-function address, so closures
  and callable objects cannot enter the API. Python requires an ordinary
  module-level function whose module and qualified name can be imported back to
  the identical object; closures, lambdas, local functions, `__main__`, and
  replacement objects fail with typed diagnostics. Names use a bounded portable
  identifier grammar and both implementation/application origins retain clear
  override diagnostics.
- Inputs and results use exact bounded JSON: at most 1 MiB, depth 64, 100,000
  nodes, finite numbers, and the shared 64-bit integer domain. A Python
  `spawn`-context process-executor regression proves that invocation transfers
  only a qualified-name string and JSON value, never a serialized callable.
- Work executes off the writer on a lazily created bounded pool. Completion is
  posted through runtime provider lane 2; callbacks are contained, task
  cancellation and optional widget scopes suppress late delivery, saturation
  is nonblocking, failures are typed, and inspection reports exact submitted,
  completed, rejected, failed, cancelled, and suppressed counters.
- `examples/python/widget_worker_dashboard.py` is a substantive consumer: it
  concurrently derives CPU, memory, and latency summaries through three
  registered worker commands, drains lane-2 completions, and headlessly renders
  their status, counters, and sparklines. The functions live in an importable
  companion package, so the example uses the same portable qualified-name seam
  as a process executor.
- Final local verification is green: warning-clean native build; 1248/1248
  CTest; 1291 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all 178 package/example sources; package/test/example/script
  byte compilation; generated-schema drift; unfinished-code and diff checks.
  No CI or workflow file was touched, per the owner's explicit instruction.
- AVUI-WID-034 is complete. AVUI-WID-035 remains partial only for persisted
  custom-widget state migration, whose format and compatibility contract are
  owned by missing file 13; that contract has not been guessed.

### M5b-9 — retained Widget painter clip-chain enforcement (COMPLETE AVUI-REN-004; M5 PARTIAL / SPEC-GATED)

- The frame pipeline already supplied a terminal-bounded root Painter, but the
  common retained `Widget::paint` path previously handed that broad surface
  directly to extension callbacks. Ordinary built-ins stayed inside their
  geometry by convention and containers manually narrowed child surfaces, but
  a custom or composite Widget could paint into a margin or escape an ancestor
  content rect without the Painter enforcing the contract. The source still
  carried an obsolete ancestor-clip TODO even though the progress matrix
  marked AVUI-REN-004 complete.
- C++ and Python Widget painting now first intersects the incoming Painter with
  the widget's non-margin bordered box and then gives `on_paint` only an exact
  content-rect surface. Child painting receives a separate content surface
  intersected with every already-applied ancestor clip; each child recursively
  applies its own bordered and content bounds. Framework-owned Frame decoration
  uses its dedicated bordered surface before its children enter the same
  content chain. Nested drop counts are folded exactly once back to the root
  Painter and therefore into ordinary frame metrics.
- `clips_children` is now an actual paint policy as well as a hit-test policy.
  The default remains true. Disabling it deliberately relaxes only the parent
  content intersection; margin exclusion, the inherited ancestor surface, and
  every child's own box remain hard bounds. C++ gained the same typed setter
  already present in Python, and changing the policy issues an ordinary paint
  invalidation. Inspection in both runtimes now exposes `clips_children` and
  the resolved content rect.
- Frame's border-only collapsed path applies the same bound and paints its dot
  at the resolved bordered origin, fixing the margin-offset edge case. Shared
  container helpers honor the explicit overflow policy while retaining their
  normal content clipping. Custom Canvas local painters continue to narrow
  further inside this enforced chain.
- Mirrored tests construct a parent with margin and padding plus a child whose
  own frame crosses the parent's content edge. They assert exact painted cells,
  three production drops through the nested chain, margin enforcement after
  child overflow is enabled, inspection parity, and a strict-mode
  `PaintError` at the first ancestor violation in each runtime.
- Obsolete local-development markers in the pipeline, diff, text helper, and
  structural-mount comments were replaced with the completed current
  contracts. Python's external-editor service is now a proper abstract base
  rather than a concrete method raising `NotImplementedError`; its callback
  and managed-suspension implementations remain unchanged.
- Final local verification is green: warning-clean native build; 1250/1250
  CTest; 1293 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all package/example sources; package/test/example/script
  byte compilation; generated-schema drift; unfinished-code and diff checks.
  No CI or workflow file was touched, per the owner's explicit instruction.

### M5b-10 — geometry-epoch collapsed-widget diagnostics (COMPLETE AVUI-LAY-006; M5 PARTIAL / SPEC-GATED)

- The per-widget `CollapseTracker` already suppressed repeats within one
  geometry epoch, but the public layout-engine sink discarded the epoch. The
  declarative runtime therefore could not include it in the diagnostic and
  incorrectly sent `widget.collapsed` through capture/target/bubble routing,
  despite Table 5.9 requiring direct delivery.
- C++ and Python collapse sinks now receive `(widget_id, geometry_epoch)` from
  the exact `LayoutContext` that produced the collapsed geometry. Re-running
  layout in that epoch remains silent; a resize epoch reports a still-collapsed
  widget once again with the new exact value.
- The native declarative host now publishes `widget.collapsed` through the
  direct event path. Its diagnostic payload contains `widget_id` and
  `geometry_epoch`, its target remains the canonical widget address, and its
  originating widget is still available to typed channel selectors.
- Common Widget inspection now exposes `too_small` in both runtimes, backed by
  the same resolved-box collapse state that controls border-only/dot painting.
  This makes the required flag observable without re-running layout.
- Mirrored engine tests cover exact sink arguments, same-epoch suppression,
  and next-epoch re-emission. Widget tests cover the inspection projection. A
  native declarative-runtime integration test constructs a genuinely collapsed
  Frame and proves direct phase, canonical target/payload, no duplicate on an
  ordinary repaint, and one new event after a resize epoch.
- Final local verification is green: warning-clean native build; 1251/1251
  CTest; 1294 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all 178 package/example sources; package/test/example/script
  byte compilation; generated-schema drift; changed-hunk unfinished-code and
  terminal-boundary scans; and diff checks. The installed clang-format 14
  whole-tree script still reports extensive pre-existing style drift in
  untouched files, so no whole-tree formatting claim is made. No CI or
  workflow file was touched, per the owner's explicit instruction.
- AVUI-LAY-006 is now complete at the engine, retained Widget, inspection, and
  declarative-runtime event boundaries. Continue the current product-local
  hardening/example queue; CI remains deferred.

### M5b-11 — exact total transform boundary (COMPLETE AVUI-DAT-035/036; M5 PARTIAL / SPEC-GATED)

- Registered transform application now admits only exact JSON values in both
  runtimes: null/boolean, finite numbers in the shared signed-int64/uint64
  integer domain, valid UTF-8 strings and object keys, and ordinary arrays and
  objects bounded to depth 64 and 100,000 nodes. Cycles, binary/custom values,
  non-finite numbers, lone surrogates, hostile argument mappings, excessive
  depth/node counts, and out-of-domain Python integers return typed
  `transform.value`/`transform.args` diagnostics instead of escaping the total
  API.
- Successful custom and built-in results pass the same boundary. Numeric
  conversion, scaling, rounding, fixed/percent/byte formatting, and timestamp
  formatting therefore cannot publish NaN, infinity, undefined casts, or
  unbounded formatting results. C++ exposes a copyable `checked_function`
  closure so long-lived binding resolution retains this boundary without
  retaining the registry or directly caching an unchecked function; Python
  compiled bindings already invoke the owning registry.
- The restricted expression lexers now require fractional/exponent digits,
  reject overflow and non-zero underflow, preserve every legal signed-int64 or
  uint64 literal without a `double` round trip, and reject integers outside
  that shared domain. Integer-only equality and ordering remain exact above
  2^53. C++ source limits count valid UTF-8 scalars like Python code points,
  while public expression evaluation validates input/output and contains all
  evaluator exceptions.
- The shared transform corpus adds exact values above double precision, both
  64-bit domain edges, exact signed/unsigned comparisons, malformed fraction
  and exponent spellings, and integer/floating range failures. Mirrored service
  tests cover invalid input, args, output, structure, encoding, cycles, and
  arithmetic overflow. Native and Python binding integrations prove a custom
  infinity result retains the widget's last good value and produces one error
  record with the exact transform name/index and `transform.value` diagnostic.
- Final local verification is green: warning-clean native build; 1254/1254
  CTest; 1307 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all 178 package/example sources and the changed tests;
  package/test/example/script byte compilation; generated-schema drift;
  changed-hunk unfinished-code and diff checks. The installed clang-format 14
  whole-tree check continues to report extensive pre-existing style drift, so
  no whole-tree formatting claim is made. No CI or workflow file was touched,
  per the owner's explicit instruction.
- AVUI-DAT-035/036 are now closed at direct registry, cached binding, managed
  worker, grammar, expression-evaluation, and error-policy boundaries. Continue
  the product-local hardening/example queue; CI remains deferred.

### M5b-12 — exact normalized event boundary (COMPLETE AVUI-EVT-001/002/003; M5 PARTIAL / SPEC-GATED)

- The previously complete-marked normalized-event surface still relied on
  permissive language JSON behavior. C++ accepted binary, non-finite, invalid-
  UTF-8, and over-deep payloads; Python accepted tuples, unbounded integers,
  mutable mappings, and other non-parity shapes. Deserialization also admitted
  non-exact envelopes, and manually constructed or subsequently mutated events
  could enter routing, channels, or headless input without revalidation.
- C++ and Python now enforce the exact 12-field `avui.event/v1` envelope and
  the same fixed taxonomy. Sequence and timestamp domains, canonical sorted-
  unique modifiers, closed phases, canonical `avui://` targets, valid-Unicode
  source/trace strings, and all handled flags are checked. Serialization always
  revalidates; parse/shape failures surface as typed `EventError` values rather
  than implementation JSON exceptions.
- Payloads admit only exact JSON null/boolean/string/array/object values,
  finite numbers, and the shared signed-int64/uint64 integer domain. Strings
  and object keys must be valid Unicode/UTF-8; depth is capped at 64 and total
  nodes at 100,000. Python defensively copies accepted values and detects
  cycles without invoking arbitrary deepcopy hooks. Both runtimes expose a
  specific `InvalidPayload` error kind.
- Framework-authority emitters reject the application-reserved `user.*`
  namespace before emission; application-authority emitters opt in explicitly.
  C++ trace IDs are now supplied as part of emission rather than written after
  validation, including command, widget-error, and unhandled-key records.
- Router dispatch (ordinary/direct/input), typed channel publication, and
  headless input admission revalidate an event before consuming it. This closes
  the mutable nested-payload loophole while preserving defensive headless queue
  copies. Mirrored integration tests mutate an otherwise valid payload into an
  invalid value and prove all three ingress classes reject it.
- `tests/events/event_conformance.json` is the shared cross-runtime taxonomy
  and envelope corpus. It covers all fixed event names plus governed prefixes,
  exact valid records, both 64-bit edges, missing/extra fields, wrong field
  types, noncanonical modifiers, timestamp overflow, invalid addresses, and
  schema/type failures. Runtime-local hostile corpora add NaN/infinity, binary
  or custom values, invalid Unicode, cycles, and excessive depth.
- Final local verification is green: warning-clean native build; 1261/1261
  CTest; 1326 Python tests passed with 6 native-Windows skips; repository Ruff;
  strict mypy over all 178 package/example sources; shared-corpus JSON parsing;
  changed-hunk style checks; and diff checks. No CI or workflow file was
  touched, per the owner's explicit instruction.
- AVUI-EVT-001/002/003 are now closed at emitter, serialization, deserialization,
  router, channel, and backend-input boundaries. Continue the product-local
  hardening/example queue; CI remains deferred.

### M5b-13 — complete Linux system-provider categories (AVUI-DAT-010 PARTIAL; M3 ACTIVE)

- A fresh implementation audit contradicted the progress matrix: the mandatory
  Table 7.7 `system` provider promised platform CPU, memory, process,
  filesystem, and network counters, while both factories exposed only Linux
  `/proc/loadavg` and `/proc/meminfo`. The matrix now records the product gap
  instead of treating the unpinned output shape as permission to omit four
  categories and most of the fifth.
- C++ and Python retain the legacy `loadavg` and raw `meminfo` views and add
  exact stable metric names: `cpu`, `memory`, `process`, `filesystem`, and
  `network`. Declarations are typed; only filesystem accepts a bounded valid-
  Unicode/UTF-8 path, defaulting to the platform root; all other path-bearing
  declarations fail at construction.
- Linux CPU snapshots expose logical count, tick frequency, cumulative
  user/system/idle/other ticks, and a conserved total. Memory snapshots expose
  total/available/used/free/cached and swap byte counters. Current-process
  snapshots expose PID/parent, resident/virtual bytes, thread count, and CPU
  milliseconds. Filesystem snapshots conserve used + free = total and separate
  available bytes/read-only state. Network snapshots expose bounded per-
  interface and aggregate receive/transmit bytes.
- Every procfs read is byte-bounded, numeric conversion is checked into the
  uint64 domain, counter addition/multiplication fails closed on overflow, and
  malformed/private platform details do not escape typed provider failures.
  Both registries construct the new names and reject unknown metrics or
  misplaced paths.
- Focused local evidence is green: warning-clean native build; six native
  system/registry tests; 15 Python system tests; focused Ruff and strict mypy;
  and diff checks. No CI or workflow file was touched.
- Remaining work is concrete rather than spec-gated: implement the same five
  bounded snapshot shapes through native macOS and Windows APIs, add portable
  seam/compile coverage, then restore AVUI-DAT-010/M3 to Done. CI remains
  separately deferred by the owner.

### M5b-14 — native Windows system-provider categories (AVUI-DAT-010 PARTIAL; M3 ACTIVE)

- C++ and Python now implement the same `cpu`, `memory`, `process`,
  `filesystem`, and `network` snapshot shapes through native Windows APIs.
  CPU sampling uses cumulative system times; physical/page-file memory uses
  the extended memory status; current-process memory, CPU time, parent PID,
  and thread count come from the process APIs; volume capacity/read-only facts
  use wide-character filesystem APIs; and a byte-bounded interface table is
  converted to sorted UTF-8 rows with checked aggregate counters.
- The portable system-provider default is now `cpu`; Linux-only `loadavg` and
  raw `meminfo` remain explicit compatible views and fail closed on Windows.
  Both registries and declaration tests pin that default.
- Windows libraries are linked only under the existing `WIN32` product build
  branch. Native-conditional C++ and Python integration tests assert snapshot
  conservation and stable fields; the production C++ collector also passes a
  warning-as-error MinGW syntax build from Linux.
- Focused local evidence is green: warning-clean native build; 11 native
  system/registry tests; 15 Python system tests with 6 expected Windows-only
  skips on Linux; focused Ruff and strict mypy; and strict MinGW compilation.
  No CI or workflow file was touched.
- Native macOS collectors are the only remaining AVUI-DAT-010 product gap.
  Implement them against Mach/libproc/statvfs/getifaddrs, add conditional live
  tests plus non-macOS compile/seam evidence where practical, then restore
  AVUI-DAT-010/M3 to Done. CI remains explicitly out of scope.

### M5b-15 — native macOS system-provider categories (AVUI-DAT-010 COMPLETE; M3 COMPLETE)

- C++ and Python now complete the portable `system` provider on macOS with
  the same stable snapshot shapes used on Linux and Windows. CPU snapshots
  aggregate per-processor Mach load counters and release the returned VM
  allocation. Memory combines `hw.memsize`, 64-bit Mach VM statistics, page
  size, and swap usage with checked arithmetic and conserved used/available
  totals. Current-process memory/thread facts come from libproc while CPU time
  uses the process resource API. Filesystem and bounded/sorted link-interface
  counters use native POSIX/Darwin structures.
- Linux-only `loadavg` and raw `meminfo` views now fail closed with typed
  metadata on both macOS and Windows; `cpu` remains the portable default.
  macOS links libproc only in the existing `APPLE` product branch.
- Native-conditional C++ and Python integration tests assert all five live
  categories and the legacy failure boundary. Always-runnable Python ABI tests
  pin the exact public Darwin VM, swap, task-info, and interface-prefix layouts.
  The full C++ collector passes a warning-as-error x86-64 Darwin target compile
  through Zig; the Windows collector simultaneously retains its strict MinGW
  compile evidence.
- Focused local evidence is green: warning-clean Linux native build; 11 native
  system/registry tests; 16 Python system/ABI tests with 12 expected native-
  platform skips on Linux; focused Ruff and strict mypy; Python bytecode
  compilation; and strict Darwin/Windows cross-compilation. No CI or workflow
  file was touched.
- AVUI-DAT-010 is honestly Done in both runtimes again and M3 is restored to
  Complete. AVUI-PORT-001 remains Partial only for native execution evidence,
  which the owner has explicitly deferred together with all CI work. Continue
  with substantial runnable examples and concrete product-local defects.

### M5b-16 — composed native-system library dashboard (M3 EXAMPLE COMPLETE)

- `examples/python/system_dashboard.py` is a substantive embedded-API example,
  not a one-provider/table sample. It polls five typed native `SystemProvider`
  instances (CPU, memory, current process, filesystem, and network), validates
  their stable snapshots, derives bounded percentages/human-readable totals,
  and composes the results through Dock, horizontal SplitPane, vertical Stack,
  four Frames, three ProgressBars, a keyed/sorted ListView, Labels, and a
  StatusBar.
- The full widget tree is measured, arranged, painted, and committed through a
  transactional HeadlessBackend, so its printed dashboard demonstrates real
  nested layout and widget rendering while remaining deterministic enough for
  the checked-in example runner. The interface pane uses stable keyed records;
  the telemetry cards mix progress, scalar facts, decorations, and aggregate
  status instead of reducing every source to a table.
- `examples/README.md` documents the example and its source-checkout command.
  Focused Ruff, strict mypy, and a live Linux run are green; the central example
  subprocess test will keep it runnable on future changes. No CI or workflow
  file was touched.

### M5b-17 — full local closure evidence after system/example work

- The post-change full local gate is green: **1263/1263 CTest** and **1334
  Python tests passed with 18 expected native-platform skips**. The Python
  result includes every checked-in library example in a clean subprocess and
  full declarative-gallery validation, so the new composed system dashboard is
  covered by the same consumer boundary as the rest of the gallery.
- Repository Ruff over `python/` and `examples/python/`, strict mypy over all
  **179 package/example sources**, Python bytecode compilation over package,
  examples, and tests, warning-clean native build, strict Windows MinGW and
  x86-64 Darwin target compilation of the system collector, and diff checks are
  green.
- Commits for this completed run are `3d46790` (native Windows snapshots),
  `b0c91de` (native macOS snapshots), and `097cd42` (composed native-system
  dashboard). AVUI-DAT-010 and M3 remain Complete; AVUI-PORT-001's only known
  open evidence is native non-Linux execution, deliberately deferred with CI.
  Continue from the product-local example/defect queue in
  `docs/progress_matrix.md`. No CI or workflow file was touched.

### M5b-18 — portable Python distribution metadata (COMPLETE)

- The Python wheel still declared `confy @ file:../vendor/confy` even though no
  AVUI Python production or test module imports `confy`. The generated wheel
  therefore embedded a source-tree-relative direct requirement that an
  installer could not resolve from a copied wheel.
- The unused local-path requirement is removed. AVUI/Python's source-aware
  YAML 1.2/JSON configuration pipeline remains self-contained; the remaining
  runtime requirements are ordinary portable package requirements. The root
  dependency documentation then distinguished the native Python pipeline from
  the retained C++ integration; M5b-73 later removed that unused integration
  as well.
- `python/tests/test_packaging.py` reads the authoritative project metadata and
  rejects any runtime requirement containing a `file:` URL. A clean wheel was
  built, installed outside the checkout into an isolated virtual environment,
  and successfully ran `python -m avui version --format json`; its wheel
  metadata contains only the expected registry-resolvable dependencies.
- Focused evidence is green: 5 packaging/example tests, Ruff, strict mypy over
  the package plus the new regression test, clean wheel construction,
  out-of-tree wheel invocation, and diff checks. The progress matrix's public
  API example count was also corrected to ten Python and two C++ examples. No
  CI or workflow file was touched.

### M5b-19 — exact dotted/JSON Pointer model and binding paths (COMPLETE AVUI-DAT-015…034 HARDENING)

- A direct file-06 audit found two non-gated gaps behind the previously green
  binding surface. C++ accepted a trailing-dot reference such as `model:m.`
  while Python rejected its empty property path, and neither realization
  implemented the RFC 6901 JSON Pointer alternative explicitly promised by
  Table 7.19 for source extraction.
- The shared model-path layer now parses both existing dotted/bracket notation
  and RFC 6901 pointers. Pointer tokens decode `~0`/`~1`, reject malformed
  escapes, preserve numeric object keys, select canonical array indexes only,
  reject leading-zero/`-` array tokens for lookup, and perform bounded existing-
  container traversal for assignment. Dotted-path creation behavior is
  unchanged. Python exposes typed `JsonPointerSegment`/`ModelPathSegment`
  values; C++ carries the same token distinction in `PathSegment`.
- Bindings accept the unambiguous `provider:id./pointer/tokens` spelling and
  extract provider samples through it in both runtimes, including escaped `/`
  keys. C++ now also rejects empty dotted paths at the inert reference parser,
  matching Python before graph construction.
- The registered `path` transform reuses the same pointer semantics in both
  runtimes. C++ additionally gained the Python realization's existing 512-
  character and 128-segment ceilings, closing an unbounded transform-argument
  path. Missing pointer targets remain total null results; malformed pointer
  syntax remains a typed transform/model diagnostic.
- Focused evidence is green: 80 Python model/binding/transform tests, 49 native
  model/binding/transform tests, a warning-clean native rebuild, focused Ruff,
  strict mypy over
  the complete Python data package, and diff checks. `docs/progress_matrix.md`
  now records the exact dual path syntax under AVUI-DAT-015…034. No CI or
  workflow file was touched.

### M5b-20 — exact declarative update modes and timed windows (COMPLETE AVUI-DAT-027/028/032 HARDENING)

- A contract audit found that the generated application schema required
  `update.n` and described `update.window` as a numeric time window, while the
  inert C++/Python declarations serialized `sample_n` and both binding queues
  treated `window` as a count of envelopes. Declarative sample cadence could
  therefore validate and then silently run at the default cadence, and a
  fractional time window validated structurally but failed at native runtime
  construction.
- Both declarations now use the schema's exact spellings: positive-integer
  `n` for `sample-every-N` and positive finite seconds for `window`. Canonical
  binding JSON emits only the mode-relevant parameter and omits an inferred
  empty `type`. The generated schema now rejects zero binding freshness/window
  values, matching both runtime freshness contracts.
- Window mode is a real monotonic-time aggregation in both runtimes. The first
  accepted envelope arms one bounded scheduler timer, subsequent accepted
  envelopes accumulate in the existing bounded binding queue, and the timer
  releases one ordered value array through the ordinary provider lane. Timer
  teardown is deterministic, scheduler-less embeddings fail before source
  subscription, and provider source paths are selected for every member of a
  windowed batch.
- The inert parsers now reject wrong-shaped update/queue/location objects,
  wrong scalar types, non-finite freshness/window numbers, overflowing native
  counters, binary/non-finite fallback or validation JSON, malformed binding
  references, cyclic Python containers, and excessive JSON depth/node counts
  as typed binding errors rather than leaking implementation exceptions.
- Focused evidence is green: 94 Python data/config tests and 94 native
  binding/backpressure/config/window tests;
  warning-clean native rebuild; focused Ruff; strict mypy over the complete
  Python data package and affected tests; generated-schema drift and diff
  checks. No CI or workflow file was touched. Next: run the full local gate,
  commit this slice, then continue the product-local contract audit.

### M5b-21 — full local closure after binding contract hardening

- Commit `1072609` closes the published-schema/runtime mismatch for binding
  sample cadence and timed windows, implements monotonic scheduler-backed
  aggregation in both runtimes, and makes malformed inert binding declarations
  fail through typed, bounded diagnostics.
- The post-commit full local gate is green: **1267/1267 CTest** and **1349
  Python tests passed with 18 expected native-platform skips**. The native run
  includes both C++ examples and all six declarative command/layout examples;
  the Python run includes the complete checked-in public-library example suite
  and declarative gallery.
- Repository Ruff over `python/` and `examples/python/`, strict mypy over all
  **179 package/example sources**, Python bytecode compilation over package,
  tests, and examples, warning-clean native build, generated-schema drift, and
  diff checks are green. The worktree is clean. No CI or workflow file was
  touched.
- Continue with product-local contract and branch-coverage audits. Keep native
  non-Linux execution and all CI work deferred unless the owner changes scope.

### M5b-22 — provider scheduling schema bounds (COMPLETE AVUI-DAT-017 HARDENING)

- The generated provider schema no longer admits zero values that both runtime
  configurations reject: `interval`, `timeout`, `stale_after`, `retry.max`,
  `retry.base`, and `retry.cap` are positive. `initial_delay` remains correctly
  non-negative.
- Mirrored schema regression tests cover every corrected field, and the
  generated source/Python schema copies are synchronized. Focused evidence is
  green: 8 Python schema tests, the matching native schema test, Ruff, schema
  drift, and diff checks. No CI or workflow file was touched.
- Continue the provider lane audit by realizing the published
  `coalesce: append-concat` mode instead of mapping it to non-coalescing.

### M5b-23 — bounded provider record-batch append-concat (COMPLETE AVUI-RUN-022 / AVUI-DAT-017 HARDENING)

- `CoalesceMode` now exposes the schema's third exact value,
  `append-concat`, in C++ and Python. Declarative native construction maps all
  three spellings without collapsing `append-concat` into `none`.
- Provider managers concatenate queued JSON-array record batches in arrival
  order before lane-2 saturation. The aggregate carries the newest envelope
  timestamp/sequence, the worst input quality, ordered values, summed parse
  counters, and explicit `coalesced_batches`, `sequence_first`, and
  `sequence_last` metadata. Counter addition is bounded/saturating.
- The pending aggregate stops growing at the default 10,000-record buffer
  bound. An already larger provider-owned batch remains one envelope, while
  later arrivals use ordinary bounded lane admission until it drains. Scalar
  and error envelopes under this mode never disappear: they remain exact,
  non-coalesced deliveries.
- Command-stream providers default to append-concat in both APIs. Explicit
  `none` remains supported for envelope-exact consumers; declarative
  `latest-value` is rejected for command-stream record batches as lossful.
  Stop/teardown clears pending aggregates, prevents queued deliveries after
  STOPPED, and counts the discarded work consistently in both runtimes.
- Focused and adjacent evidence is green: 407 Python data tests with 14
  expected platform skips; 33 native manager, registry, command-stream, and
  declarative construction tests; warning-clean native build; Ruff over the
  data package and touched tests; strict mypy over all 30 data-package
  sources; schema drift and diff checks. No CI or workflow file was touched.
- Continue auditing provider type construction and cross-runtime output-shape
  parity, especially file-tail parsing and declared merge/coalescing defaults.

### M5b-24 — parsed native file read/tail parity (COMPLETE AVUI-DAT-010/021…027 HARDENING)

- The C++ `file` provider no longer returns raw strings while Python returns
  record arrays. A typed `FileSpec` now carries path, read/tail mode, byte
  bound, parser declaration, UTF-8 encoding, and strict/replace/ignore decode
  policy; the legacy constructor remains as a source-compatible delegating
  overload.
- Whole-file reads are chunked under the byte ceiling, reject growth races
  beyond the limit, apply exact-value secret redaction, sanitize ANSI/OSC,
  execute the declared Table 7.12 parser, and emit replace record batches with
  parse counters. Unsupported non-UTF-8 encodings fail at inert construction
  instead of being silently misdecoded.
- Tail sweeps retain at most three undecoded UTF-8 bytes plus one bounded
  incomplete logical record, so split multibyte sequences and partial lines
  survive sweep boundaries. Inode replacement and size shrink
  finish the old parser identity before resetting; stop/restart resets offset,
  identity, parser, and retained records for a fresh acquisition cycle.
- Tail records traverse the declared bounded `RecordBuffer`. Drop-oldest,
  drop-newest, and summarize apply their exact retention/accounting policies;
  block avoids loss by draining bounded chunks into the same byte-bounded
  sweep result. Buffer counters are surfaced in envelope metadata. Both C++
  and Python file tails now default to the real append-concat mode, while
  explicit `none` remains representable.
- Native declarative construction now consumes and verifies the schema's
  `file` fields `parser`, `buffer`, `encoding`, and `errors` rather than
  rejecting validated documents as having no live adapter. The shared command
  parser-declaration adapter was factored once so command and file options
  cannot drift.
- Focused evidence is green: 11 native file/declarative tests, the broader 51
  native provider/registry/parser tests, 32 Python file/provider tests, a
  warning-clean native build, focused Ruff and strict mypy, and diff checks.
  No CI or workflow file was touched.
- Next: move the C++ file acquisition/sanitization work onto a bounded
  executor and add overlap/executor-saturation accounting to match Python's
  writer-safe realization.

### M5b-25 — bounded off-writer native file acquisition (COMPLETE AVUI-RUN-040 / AVUI-DAT-010/019 HARDENING)

- C++ file-provider acquisition is no longer executed by the runtime writer.
  Path-secret resolution, filesystem metadata/read calls, UTF-8 decoding,
  sanitization, parsing, and tail-buffer mutation run on a bounded
  `ThreadExecutor`; immutable results return through lane 2 for provider FSM,
  envelope, retry, and subscriber handling.
- `RuntimeProviderServices` and `ProviderFactoryServices` now accept an
  injectable file executor. Declarative file construction consumes the shared
  schema's `max_parallel` field, validates its positive 32-bit bound, and
  passes the executor through the registry instead of silently selecting an
  unrelated runtime resource.
- Read providers implement scheduler-consistent manual refresh and all bounded
  overlap policies. Queue depth is one with collapse counting, parallel runs
  require the declared cap, superseded kill runs receive cooperative private
  cancellation, and ordered tails reject parallel overlap. Stop invalidates
  the acquisition generation and discards late completions without mutating
  provider state.
- `FileProviderCounters` exposes sweeps, bytes, records, batches, rotations,
  truncation, skip/queue/collapse/kill decisions, executor rejection, lane
  rejection, and active-run count. Bounded executor saturation becomes a typed
  provider failure and follows ordinary retry/probe scheduling.
- Tail acquisition is serialized around its ordered cursor/parser state, and
  the public buffer accessor now returns a locked snapshot so diagnostics do
  not race the worker-owned live buffer.
- Native tests use bounded real-time waits around worker completion and prove
  off-writer secret resolution, queue depth/collapse, cooperative kill,
  executor saturation, retry/probe recovery, parsed read/tail output, rotation,
  buffer bounds, and declarative executor/max-parallel wiring. The focused 15
  native file/runtime tests, the full **1283/1283 CTest** gate, the mirrored 32
  Python file/provider tests, and a warning-clean native rebuild are green.
  Diff checks are clean. No CI or workflow file was touched.
- Next: commit this slice, then continue the product-local provider audit.

### M5b-26 — declared native command decoding policies (COMPLETE AVUI-DAT-013/021/023 HARDENING)

- A provider-contract audit found that Python command and command-stream specs
  consumed the schema's `encoding` and `errors` fields, while native runtime
  construction rejected those validated keys and both native acquisition paths
  silently used replacement decoding.
- Native `CommandSpec` now carries `encoding` and `errors`. Declarative command
  and command-stream construction consumes both fields; the native core
  accepts the explicit `utf-8`/`utf8` spellings and fails inertly for unsupported
  encodings or error-policy names instead of silently misdecoding bytes.
- The UTF-8 strict/replace/ignore decoder is now a shared incremental parser
  primitive used by file and command providers. Snapshot commands decode the
  complete bounded output before sanitization/parsing. Command streams retain
  at most three incomplete bytes across source chunks, so a multibyte scalar
  split at arbitrary read boundaries is reconstructed exactly.
- Strict snapshot decode faults become run-level error samples. A strict
  streaming fault cooperatively cancels the process acquisition but retains
  its typed decode error, so stream completion follows ordinary provider
  failure/retry accounting rather than being mistaken for an external
  cancellation. Replace and ignore remain total.
- Captured stderr and provider diagnostic text are independently replacement-
  decoded and sanitized before metadata recording, preserving valid display-
  safe UTF-8 even when a failing child emits hostile bytes or terminal control
  sequences.
- Regression coverage proves snapshot strict/replace/ignore behavior, split
  streaming UTF-8, strict stream failure classification, closed direct API
  validation, and declarative field consumption. The focused 39 native
  command/parser/config tests, full **1287/1287 CTest** gate, and mirrored 77
  Python command/stream/parser tests are green. Diff checks are clean. No CI or
  workflow file was touched.
- Next: commit this slice and continue auditing cross-runtime provider
  construction and preprocessing behavior.

### M5b-27 — closed native command execution declarations (COMPLETE AVUI-DAT-011…013 HARDENING)

- The native provider registry no longer silently ignores malformed command
  execution fields. Command and command-stream declarations require exactly
  one compatible non-shell `argv`/`cmd` form or shell `cmd`/`command` form;
  ambiguous and missing forms fail inertly before provider construction.
- Registry adapters now require exact types and bounds for `shell`, `env`,
  `env_clear`, `max_output`, `stderr`, `ok_exit_codes`, `kill_grace_ms`,
  `overlap`, `max_parallel`, `sandbox_hook`, and `parser.kind`. Exit-code
  arrays must be non-empty, integer-valued, in native range, and unique;
  numeric output, grace, and parallel limits cannot wrap through unsigned
  conversions.
- Both native command constructors share a defensive direct-API validator.
  It rejects conflicting execution forms, empty executables, invalid UTF-8 or
  embedded NUL in command/cwd/environment text, illegal environment names,
  zero/oversized output limits, invalid stderr enum values, empty/duplicate
  success-code sets, invalid signals, negative grace, zero parallel caps, and
  unstable sandbox-hook names before a worker or process is started.
- Regression coverage includes the valid shell `command` alias, malformed
  registry declarations across command and command-stream, and direct
  programmatic construction failures. The warning-clean native build, full
  **1290/1290 CTest** gate, mirrored **72 Python command/execution/provider
  tests**, and diff checks are green. No CI or workflow file was touched.
- Next: continue the provider preprocessing audit, especially incremental
  sanitization across arbitrary command-stream and file-tail chunk boundaries.

### M5b-28 — incremental native provider sanitization (COMPLETE AVUI-DAT-023/029 HARDENING)

- Added a native `IncrementalParserSanitizer` matching the established Python
  parser pipeline. It carries ANSI CSI, OSC, DCS/SOS/PM/APC, escape-
  intermediate, tab-column, and completion state across arbitrary decoded
  text chunks while retaining no escape payload bytes. Unterminated control
  strings therefore remain O(1) state and are discarded at source completion.
- The shared line-stream adapter now keeps both UTF-8 decoder and sanitizer
  state across `feed()` calls; the previous documented one-shot caveat is
  removed. Split OSC payload newlines cannot become record boundaries.
- Native command streams now use one sanitizer per process run after
  incremental strict/replace/ignore decoding and before the declared parser.
  Native file tails preserve the same sanitizer state across filesystem
  sweeps and finish it on rotation before resetting parser identity.
- One-shot `sanitize_for_parsing` is implemented through the same state
  machine, preventing batch and streaming sanitization semantics from
  drifting. Display-cell tab expansion and replacement of non-structural
  controls remain unchanged.
- Adversarial tests split OSC/CSI/DCS introductions, payloads, terminators,
  and payload newlines across parser, line-adapter, command-stream, and
  file-tail boundaries. The warning-clean build, full **1294/1294 CTest**
  gate, mirrored **84 Python parser/stream/file tests**, and diff checks are
  green. No CI or workflow file was touched.
- Next: continue provider parity review for declarations or acquisition work
  still accepted by the schema/API but not consumed by the native runtime.

### M5b-29 — parser-aware lexical-tab sanitization (COMPLETE AVUI-DAT-021/023 HARDENING)

- A cross-runtime parser audit found that the native provider preprocessing
  path expanded every tab before parsing. This made the declared `tsv` parser
  and explicit tab delimiters for `csv`, `columns`, and `kv` unusable through
  command/file providers even though direct parser-corpus tests were green.
- Added one shared `parser_preserves_lexical_tabs()` rule matching Python:
  TSV always preserves tabs; CSV `delimiter`, columns `sep`, and KV
  `sep`/`pair_sep` preserve them only when explicitly set to a literal tab.
  Raw/lines and other parser declarations continue expanding content tabs to
  display-cell stops before parsing.
- Batch `sanitize_for_parsing` now has a parser-aware overload. Snapshot
  commands and whole-file reads use it, while command streams and file tails
  construct their incremental sanitizer with the same parser-specific mode.
  File-tail resets preserve the chosen mode across rotation/restart.
- Provider-level regressions prove TSV headers and rows through snapshot
  command, command-stream, file-read, and file-tail acquisition, plus unit
  coverage for all supported lexical-tab declaration forms and ordinary raw
  tab expansion.
- The warning-clean native build, full **1299/1299 CTest** gate, mirrored
  **93 Python parser/command-stream/command-provider/file/streaming tests**,
  and diff checks are green. No CI or workflow file was touched.
- Next: continue auditing bounded parser-work parity and native code-level
  command/file declaration controls not represented in the shared schema.

### M5b-30 — bounded sync/async callable providers (COMPLETE AVUI-DAT-001/003/010 HARDENING)

- A provider-contract audit found that both callable providers invoked their
  registered callback directly from the runtime writer. A slow trusted
  callback could therefore freeze input/rendering, Python accepted no
  awaitable result, and neither realization applied the declared overlap
  policy to an in-flight callable run.
- Runtime-managed callable acquisition now always uses a bounded worker
  executor and returns immutable completion results through provider lane 2.
  The direct `poll()` surface remains available only as an explicit embedding
  call; provider lifecycle scheduling never invokes it on the writer.
- C++ accepts ordinary, cooperatively cancellable, future-returning, and
  cancellable-future functions. Python accepts ordinary or awaitable functions
  with zero arguments or one required `CallableCancellation` argument; an
  awaitable is driven entirely within its worker thread. Scope stop requests
  cancellation and generation/run identity discards late results without
  changing lifecycle state or publishing a sample.
- Callable scheduling now has the same bounded skip, depth-one queue with
  collapse, explicit-cap parallel, and cooperative kill behavior as the other
  asynchronous pull providers. The per-run `timeout` deadline requests
  cooperative cancellation, publishes a typed timeout failure immediately,
  discards any eventual late value, and enters ordinary retry/probe scheduling.
  Completion, timeout, skip/queue/collapse/kill, executor/lane rejection,
  late-discard, and active-run counters are exposed in both APIs. Executor
  saturation is likewise a typed provider failure.
- Native declarative construction can resolve trusted sync, scoped,
  future-returning, or scoped-future registrations by provider ID. It consumes
  the validated positive `max_parallel` declaration and accepts an injected
  callable executor; multiple resolver services fail closed. Serialized
  callables remain impossible. Python exports its callable executor,
  cancellation, task, counters, and default-executor surfaces as library APIs.
- Existing binding, freshness, status, group-operation, combined-provider, and
  golden tests now wait for the real completion boundary. Manual/group refresh
  correctly reports submission acceptance; a later callback failure is
  delivered through the provider lifecycle instead of pretending to be a
  synchronous command result.
- Verification is green: warning-clean native build; full **1308/1308 CTest**;
  full **1360 Python tests passed with 18 existing platform skips**; repository
  Ruff; strict mypy over 167 package files; and clean diff checks. No CI or
  workflow file was touched.
- Next: continue the product-local audit for concrete non-spec-gated gaps; CI
  remains explicitly out of scope at the owner's request.

### M5b-31 — bounded native parser pipeline and stream accounting (COMPLETE AVUI-DAT-021…023/027 HARDENING)

- A provider-parity audit found that native file tails bounded each filesystem
  sweep but not parser-owned state retained across sweeps. An unfinished JSON
  document, multiline regex subject, or quoted CSV record could therefore grow
  beyond the declared work window. Native command/file paths also duplicated
  decode/sanitize/parser glue instead of sharing Python's already public
  bounded pipeline.
- Added the public C++ `ParserPipeline` and `parse_bytes` surfaces with an exact
  raw-byte work ceiling, incremental strict/replace/ignore UTF-8 decoding,
  fixed-memory hostile-control sanitization, parser-aware tab handling, total
  record parsing, drainable records, typed lifecycle errors, and explicit
  logical-record checkpoints. Direct command/file APIs now expose validated
  `tab_width` and `max_parse_bytes` controls matching Python without inventing
  new serialized configuration keys.
- Snapshot commands, command streams, whole-file reads, and file tails now use
  the same native pipeline. Tail checkpoints reset the work window only after
  real record/counter progress and only when the parser retains no incomplete
  logical record; whole-document JSON, multiline regex, open quoted records,
  split UTF-8, and split sanitizer state therefore remain cumulatively bounded
  across arbitrary source chunks and sweeps.
- Parser objects now reject feed/finish after completion and ignore further
  input after a run error. C++ CSV, JSON, and multiline-regex parsers publish
  their true checkpoint safety; Python multiline regex now does the same.
- Native command streams now carry malformed, skipped, and short-row deltas
  through the bounded provider path even when no record was emitted. A parser
  failure owns those counters on its typed failure sample rather than emitting
  a misleading empty success first; clean accounting-only streams still
  publish an observable empty append batch.
- Regression coverage proves byte-at-a-time UTF-8/control sanitization,
  pipeline lifecycle and size failures, safe/unsafe checkpoint boundaries,
  bounded whole-document tails across sweeps, progressing line-tail rearming,
  command and command-stream parser-limit failures, declaration rejection, and
  recordless stream accounting. Verification is green: warning-clean native
  build; full **1315/1315 CTest**; full **1360 Python tests passed with 18
  existing platform skips**; repository Ruff; strict mypy over 167 package
  files; and clean diff checks. No CI or workflow file was touched.
- Next: continue auditing non-spec-gated provider/runtime gaps, especially
  completion-post rejection and lifecycle recovery outside the callable path;
  CI remains explicitly out of scope at the owner's request.

### M5b-32 — bounded asynchronous provider completion recovery (COMPLETE AVUI-DAT-001…003/015…020 HARDENING)

- Audited every command, command-stream, and file worker completion path after
  the callable-provider hardening. Native command completions previously
  ignored lane-2 admission, native file completions counted rejection but left
  the run active forever, and both Python completion-drain messages could be
  admitted and later evicted by another coalescible provider message. Those
  cases could strand gauges, suppress retry scheduling, or retain run state.
- Every admitted command/file run now owns a writer-scheduler deadline in both
  realizations. Normal completion cancels it; deadline expiry removes the run,
  requests cooperative cancellation, publishes a typed timeout sample, and
  enters ordinary retry/probe scheduling. Rejected completion posts are
  counted, stopped/superseded work is discarded without a false failure, and
  timeout, queue-rejection, late-discard, and active-run counters are exposed.
- Native command streams now use a distinct run identity, cancellation token,
  parser accounting set, flush guard, and timeout for every generation. The
  previous shared cancellation pointer allowed an old non-cooperative worker
  to observe or cancel a replacement token, while an old end callback could
  mark the new stream stopped. Flush, failure, end, and timeout callbacks now
  validate run identity; cancelled workers cannot ingest after the timeout
  boundary; buffered partial records are drained or cleared deterministically;
  and late workers cannot mutate replacement lifecycle or accounting.
- Python command streams apply the matching generation boundary and deadline.
  Completion-post rejection is counted, completion eviction recovers at the
  deadline, stale batches are rejected by the accepting generation, and an old
  worker finishing after restart cannot publish records or clear the new
  stream's active state. Stop and rebind paths cancel their owned timers and
  account for discarded runs.
- Deterministic regressions saturate provider lane 2, evict already-admitted
  Python drain callbacks, block secret lookup past cancellation, and hold an
  old stream worker until its replacement is live. Verification is green:
  warning-clean native build; full **1322/1322 CTest**; full **1366 Python
  tests passed with 18 existing platform skips**; five consecutive focused
  Python stream runs; repository Ruff; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: audit the remaining worker-backed binding, widget, and model completion
  paths for the same admission/eviction recovery invariant. CI remains
  explicitly out of scope at the owner's request.

### M5b-33 — bounded binding and widget completion recovery (COMPLETE AVUI-DAT-036 / AVUI-WID-020/034 HARDENING)

- Audited the remaining worker-backed binding, table-sort, generic widget-
  worker, theme-watcher, and model-notification completion paths. Managed
  binding transforms, mounted table sorts, and the generic widget-worker
  facility were the three paths where an admitted lane-2 completion could be
  rejected or subsequently evicted while consumer-owned active state remained
  unresolved. Model notifications have no worker-run lifecycle to strand;
  theme reload completions use the non-evicting Internal lane, and explicit
  post rejection already clears their in-flight state for the next poll.
- Managed binding transforms now assign one generation and configurable
  writer-scheduler deadline to every accepted invocation. Normal completion
  cancels the deadline; expiry emits a typed `transform.worker_timeout` record
  with exact input type, sequence, transform name, and transform index, clears
  the in-flight gate, resumes the bounded binding queue, and ignores the old
  generation if it arrives later. Worker-lane rejection, timeout, completion,
  saturation, and late-discard counters are exposed in both APIs.
- Asynchronous table sorts now use the mounted tree scheduler and a
  configurable deadline. Timeout restores the `sorting=idle` interaction,
  retains the unsorted filtered index, clears the requested sort, diagnoses
  the failure, and completes a correlated pending `table.sort` command as
  failed. Superseded, unmounted, timed-out, and late generations cannot mutate
  keyed identity. Inspectable counters cover submission, saturation, normal
  completion, lane rejection, timeout, and late discard.
- The application-owned generic widget-worker facility now requires and
  outlives its scheduler. Each accepted task owns a deadline and outstanding
  record. Normal delivery cancels that record; cancellation and shutdown clear
  it immediately; and an admitted-then-evicted completion produces one typed
  `completion-timeout` callback on the writer before discarding the late
  result. Inspection includes timeout, late-discard, outstanding, queue-
  rejection, cancellation, delivery, and callback-failure counts.
- Deterministic regressions block transform/sort workers, saturate or disable
  provider-lane admission, and explicitly evict an already-admitted generic
  worker completion. They prove recovery, pending-command completion, queued-
  sample progress, and late-generation isolation. Verification is green:
  warning-clean native build; full **1327/1327 CTest**; full **1371 Python
  tests passed with 18 existing platform skips**; repository Ruff; strict mypy
  over 167 package files; and clean diff checks. No CI or workflow file was
  touched.
- Next: continue the product-local audit for other asynchronous state
  machines; theme reload and model notifications need no recovery change. CI
  remains explicitly out of scope at the owner's request.

### M5b-34 — bounded composer submission completion (COMPLETE AVUI-AGT-006 HARDENING)

- Audited the remaining `agent-composer` asynchronous path and found that its
  submission handler differed from the already-bounded completion adapter: a
  rejected or admitted-then-evicted lane-2 result left `submission_pending`
  set indefinitely and kept the composer busy.
- Handler-backed submissions now require the mounted scheduler and own a
  validated, code-configurable 30-second default deadline (bounded to five
  minutes). Normal completion and explicit cancellation clear the timer;
  expiry invokes the handler cancellation callback, retains the exact draft,
  clears pending state, diagnoses `submission timed out`, and rejects any late
  generation. Rejected result posts and timeouts are independently inspectable.
  The free-threaded Python counters are lock-protected.
- Deterministic native and Python regressions enqueue a successful submission
  result, evict that already-admitted callback from the provider lane, advance
  the virtual deadline, and prove the composer becomes editable with its draft
  and history intact. Verification is green: warning-clean native build; full
  **1328/1328 CTest**; **1370 unaffected Python tests plus the two CLI tests on
  immediate rerun** (the first concurrent gate raced the native linker and saw
  a temporary non-executable output file), with 18 existing platform skips;
  repository Ruff; and strict mypy over 167 package files.
- Next: finish the async-state audit at the post-resolution button-confirmation
  handoff and the buffered Python channel-provider flush. A confirmation
  recovery must not impose a timeout on the user's decision itself. CI remains
  explicitly out of scope at the owner's request.

### M5b-35 — loss-proof button confirmation handoff (COMPLETE AVUI-WID-014 HARDENING)

- Button confirmation requests now require the mounted scheduler and create a
  generation-scoped, thread-safe one-result mailbox. The service callback
  publishes the decision before posting its ordinary input-lane handoff.
- A single bounded 50 ms scheduler watchdog remains inert while the human is
  deciding. Once a decision exists, it consumes the mailbox only if the normal
  handoff was rejected or admitted and later evicted. Normal delivery,
  cancellation, request failure, unmount, and disposal cancel the watchdog;
  stale and duplicate resolutions cannot execute a command.
- Inspection exposes rejected and recovered resolution counts. Mirrored
  deterministic tests evict an accepted confirmation callback, advance the
  virtual clock, and prove the requested command executes exactly once while
  the button leaves busy state. Focused native/Python button suites, Ruff, and
  strict mypy are green. No CI or workflow file was touched.
- Next: recover admitted-then-evicted buffered channel-provider flushes and
  align the native channel path with the bounded Python handoff. CI remains
  explicitly out of scope at the owner's request.

### M5b-36 — bounded channel-provider handoff recovery (COMPLETE AVUI-DAT-025 HARDENING)

- Native `channel` no longer calls provider lifecycle/delivery code directly
  from a publisher thread. Both runtimes now normalize each accepted event
  into a generation-scoped, mutex-protected 1,024-record drop-oldest buffer,
  then perform provider delivery only on the writer through lane 2.
- Each flush drains at most 128 records. A single 50 ms provider-scheduler
  watchdog observes the buffer without touching an empty stream; if the
  ordinary coalescible flush was rejected, evicted, or starved past its lane
  batch, the timer drains the same generation and leaves any stale queued
  callback harmless. Stop/restart clears buffered records and cancels the
  watchdog before releasing runtime services.
- Native now exposes the same thread-safe buffer snapshot and channel-specific
  counters as Python: received events, source drops, queue rejection, and
  recovered flushes. Source eviction also feeds the ordinary provider dropped
  counter before retained records are delivered.
- Mirrored regressions publish off-writer, explicitly evict an admitted flush,
  advance virtual time, and prove exact delivery. Native additionally proves
  burst retention is capped, oldest loss is visible, and retained ordering is
  exact. Verification is green: warning-clean full native build; full
  **1331/1331 CTest**; full **1374 Python tests passed with 18 existing
  platform skips**; repository Ruff; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: audit the provider manager's own pending/coalesced sample and state
  fan-out for discard recovery, then run the combined full verification gate.
  CI remains explicitly out of scope at the owner's request.

### M5b-37 — loss-aware provider-manager fan-out (COMPLETE AVUI-RUN-022 / AVUI-DAT-001…009 HARDENING)

- The C++ and Python provider managers now retain every undelivered fan-out
  value until a subscriber callback consumes it. Latest-value and bounded
  append-concat traffic keeps the existing pending slot; explicit-none,
  append overflow, and append non-batch traffic use a 1,024-sample drop-oldest
  ordered mailbox per provider. Bindable state transitions use a separate
  64-event drop-oldest mailbox, so every retained lifecycle edge remains
  ordered and observable.
- Each provider owns one 50 ms writer-scheduler recovery pass. Rejected or
  admitted-then-evicted lane-2 callbacks leave their mailbox record intact;
  the recovery pass drains up to 128 ordered samples, drains retained state
  transitions in order, and consumes the current latest/append pending value.
  Stale queued callbacks become harmless no-ops. Stop drops and accounts only
  retained samples while preserving the provider's stopping/stopped state
  transitions for subscribers.
- The successful path still posts one ordinary callback per non-coalesced
  sample or state transition. This preserves the existing cross-provider
  arrival order and application sequence domain; a combined-provider and
  display-list golden caught and prevented an earlier batching regression.
  Latest and append-concat retain their original queue coalescing behavior.
- Public manager counters expose sample/state queue rejection, recovered
  sample/state delivery, and bounded mailbox eviction. Mirrored deterministic
  regressions cover explicit callback eviction, shutdown-admission rejection,
  ordered lifecycle recovery, and a full append aggregate followed by ordered
  overflow.
- Verification is green: warning-clean full native build; full **1335/1335
  CTest**; full **1378 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.
- Next: continue the product-local audit at remaining queue-mediated
  notification and subscriber handoffs, taking only concrete reproducible
  gaps. CI remains explicitly out of scope at the owner's request.

### M5b-38 — loss-aware model notifications (COMPLETE AVUI-DAT-030 HARDENING)

- Registry-attached observable models in both runtimes now retain a pending
  notification until an observer callback actually consumes the latest model
  version. The existing per-model lane-2 coalescing remains unchanged; normal
  observers still re-read one latest-value snapshot after a mutation burst.
- Every registered model receives the application scheduler and owns one
  bounded 50 ms recovery timer while a notification is pending. Queue
  rejection leaves the pending state intact, and an admitted callback later
  evicted by provider-lane pressure is recovered by the timer. A stale queued
  callback is harmless, while a mutation made reentrantly by an observer arms
  an independent follow-up notification instead of being cleared by the
  current delivery.
- Native and Python APIs expose matching notification rejection/recovery
  counters. Mirrored deterministic tests cover shutdown-admission rejection,
  explicit eviction of an already-admitted notification, latest-version
  observation, and reentrant mutation delivery.
- Verification is green: warning-clean full native build; full **1338/1338
  CTest**; full **1381 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.
- Next: audit the remaining Internal-lane widget-tree, tag-index, and style
  invalidation posts for rejected-final-state recovery. Internal messages are
  not evicted, so only concrete rejection paths need changes. CI remains
  explicitly out of scope at the owner's request.

### M5b-39 — loss-aware binding pumps (COMPLETE AVUI-DAT-037…040 HARDENING)

- Binding samples were already retained in each bounded binding queue, but the
  single coalescible lane-2 pump was only represented by `pump_posted`. Queue
  rejection cleared that flag without scheduling another attempt, while an
  admitted callback evicted by later provider traffic left it set forever.
  Both cases could strand the retained update until another source mutation.
- Native and Python bindings now own one 50 ms writer-scheduler recovery timer
  while a deliverable sample is pending. Normal pump delivery cancels it;
  rejection leaves the sample queued and clears the posted flag; and recovery
  consumes the same queue directly on the timer lane. Managed transforms keep
  their existing per-binding order and deadline path, and detach cancels the
  recovery state. Public counters expose pump queue rejection and recovered
  delivery in both APIs.
- Mirrored deterministic regressions cover shutdown-admission rejection and
  explicit eviction of an already-admitted binding pump. Verification is
  green: warning-clean full native build; full **1340/1340 CTest**; full
  **1383 Python tests passed with 18 existing platform skips**; repository
  Ruff; strict mypy over 167 package files; and clean diff checks. No CI or
  workflow file was touched.
- Generic deferred widget mutations plus tag-index/style posts return rejection
  to their callers. Lifecycle hook batches had a different loss mode and are
  addressed in M5b-40 below. Next: continue with the next concrete,
  reproducible runtime gap. CI remains explicitly out of scope at the owner's
  request.

### M5b-40 — bounded lifecycle-hook recovery (COMPLETE AVUI-WID-003 HARDENING)

- Widget lifecycle hooks are required to run on the runtime queue, but a full
  Internal lane previously rejected the chained batch and immediately counted
  every remaining mount/show/ready/visibility/unmount hook as dropped. Table
  6.1 only authorizes dropping a hook after its widget has crossed the unmount
  gate, so transient queue pressure could suppress required widget setup or
  cleanup.
- Both WidgetTree realizations now retain rejected hook batches in a tree-owned
  FIFO capped at 512 batches and retry one batch through a single 50 ms
  scheduler timer. Each runtime message still handles at most 64 deliveries;
  the ordinary path creates no timer; accepted Internal messages cannot be
  evicted; and teardown cancels the timer and applies the existing per-widget
  dropped-hook accounting to any retained work. Tree counters expose queue
  rejection and recovered batches.
- Mirrored regressions fill the Internal lane, mount a recording widget, prove
  that only `on_create` ran synchronously, drain the pressure, advance virtual
  time, and verify `on_mount` then `on_show` execute with zero hook drops.
  Verification is green: warning-clean full native build; full **1341/1341
  CTest**; full **1384 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. The
  remaining matrix items are predominantly gated by the absent snapshot,
  control, ABI, and traceability specifications; CI remains explicitly out of
  scope at the owner's request.

### M5b-41 — cooperative binding flow control (COMPLETE AVUI-DAT-028 HARDENING)

- `pause-upstream` previously returned a counted refusal from the bounded
  binding queue but every caller dropped that sample. It is now a real,
  capability-checked contract in both runtimes. Scheduler-driven pull
  providers pause their next acquisition in the Provider base; self-scheduled
  and push providers opt in only when their concrete source can stop without
  loss.
- ProviderManager now offers a flow-aware subscription. When a binding queue
  is full, the manager retains the exact refused sample per subscription,
  pauses the provider, and retries the retained sample as soon as the binding
  pump pops an envelope. Acquisition resumes only after every paused
  subscription has accepted its retained sample. Public manager counters
  expose pauses, resumes, and deferred samples.
- Bindings reject `pause-upstream` during construction for model/widget
  sources and providers without flow-control capability. This removes the old
  false-lossless configuration path. Window bindings resume into a fresh
  declared window, while every-sample bindings preserve exact order.
- Mirrored integration tests use a cooperative push provider to fill a
  depth-one binding, prove the second sample is deferred rather than dropped,
  and verify exact pause/resume accounting and final delivery. Validation tests
  cover unsupported non-provider sources.
- Verification is green: warning-clean full native build; full **1342/1342
  CTest**; full **1386 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-42 — full timer-lane rejection remains non-blocking (COMPLETE AVUI-RUN-034/038 HARDENING)

- Native `Scheduler::run_due()` retained a due timer when lane 3 rejected its
  post, then immediately continued the same loop. Because that timer was still
  due and the full lane could not drain while `run_due()` held the writer, the
  same timer was selected and rejected forever. Python already stopped after
  retaining the first rejected timer.
- Native scheduling now breaks after the first rejected due timer. The timer
  remains scheduler-owned at the current monotonic deadline and posts on the
  next cycle after capacity returns; no callback or repeating-timer state is
  lost.
- Mirrored regressions fill all 512 timer-lane slots with distinct messages,
  schedule an immediately due one-shot, verify `run_due()` returns with the
  timer still pending, drain the pressure, and prove the retained callback
  fires exactly once.
- Verification is green: warning-clean full native build; full **1343/1343
  CTest**; full **1387 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-43 — lossless in-flight flow-controlled bursts (COMPLETE AVUI-DAT-028 HARDENING)

- Cooperative flow control initially retained the exact refused sample, but
  provider fan-out callbacks already queued before the pause could continue
  consuming later envelopes. Because the subscription already owned one
  deferred sample, those additional in-flight envelopes were counted and
  dropped even though the provider stopped producing as soon as it observed
  the pause.
- Both provider managers now leave pending and ordered sample mailboxes intact
  while the provider is flow-paused. State transitions remain independently
  deliverable. Recovery timers do not churn against paused sample work, and a
  successful resume posts one coalesced lane-2 recovery pass that drains the
  retained burst in bounded batches, stopping immediately if capacity asks for
  another pause.
- The mirrored integration regression now emits five samples before the writer
  drains a depth-one binding. All five arrive in order through two exact
  pause/resume cycles, and the provider reports zero dropped posts.
- Verification is green: warning-clean full native build; full **1343/1343
  CTest**; full **1387 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-44 — provider ownership closes permanently (COMPLETE AVUI-DAT-003/006 HARDENING)

- The Python provider manager already rejected registration and start after
  manager shutdown or application-root teardown. Native registration had no
  equivalent guard, and native start checked only provider state. C++ could
  therefore create a child scope below an already torn-down root or restart a
  provider after its manager had permanently shut down.
- Native `add()` and `start()` now fail with typed `ProviderError` before
  mutating state when manager/application ownership is dead. Null provider
  registration is also rejected instead of dereferenced. Manual refresh now
  checks dead ownership before lookup and returns the same structured failure
  as Python, including for an unknown ID after shutdown.
- Mirrored lifecycle regressions cover post-shutdown and post-root-teardown
  add/start/refresh behavior; native coverage additionally exercises null
  registration. Verification is green: warning-clean full native build; full
  **1346/1346 CTest**; full **1389 Python tests passed with 18 existing
  platform skips**; Ruff over project Python/examples; strict mypy over 167
  package files; and clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-45 — closed, failure-aggregating scope teardown (COMPLETE AVUI-RUN-031/035/036 HARDENING)

- Native `Scope` previously accepted children and cleanup callbacks after
  teardown, did not propagate an already-requested cancellation to a child
  created before teardown, and stopped unwinding at the first thrown cleanup.
  The last case could leave sibling scopes and parent cleanup obligations
  untouched. Python already closed post-teardown registration and aggregated
  cleanup errors, but both runtimes allowed a cleanup callback to mutate the
  ownership lists reentrantly while teardown was iterating them.
- Both runtimes now expose a closing state. Child creation, cleanup
  registration, and cleanup removal are rejected during unwind; reentrant
  teardown is harmless; and late children of a cancelled scope begin
  cancelled. Native scope ownership is also closed permanently after teardown
  and exposes removable cleanup handles matching Python.
- Native teardown catches every child and callback failure, finishes the full
  child-first/reverse-registration unwind, marks the scope torn down, and then
  raises `ScopeCleanupError` with the complete `exception_ptr` set. Mirrored
  tests cover removal, cancellation inheritance, closed ownership, and
  reentrant mutation; native tests additionally prove two failures aggregate
  without suppressing later cleanup.
- Verification is green: warning-clean full native build; full **1350/1350
  CTest**; full **1390 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-46 — shutdown observers cannot strand cleanup (COMPLETE AVUI-RUN-026/030/031 HARDENING)

- Native shutdown transitioned to `STOPPING` before notifying lifecycle
  observers. If an observer threw, the exception escaped before the ordered
  shutdown steps began; the application then remained `STOPPING`, and every
  later shutdown request returned as idempotent. Python already contained
  this path and completed cleanup.
- Native `run_shutdown()` now recognizes an observer failure after the state
  commit, records it as a cleanup error, and continues the full cancellation,
  unmount, diagnostic, restoration, termination, and exit-policy sequence.
  Non-`std::exception` observer and step failures are contained too.
- Scope aggregate failures are flattened into one application cleanup record
  per underlying exception in both runtimes. This preserves the actual error
  set while still completing terminal restoration and marking the application
  terminated. Mirrored regressions inject two root-scope cleanup failures and
  prove both remain visible after the restoration hook; native coverage also
  mirrors the hostile shutdown-observer case.
- Verification is green: warning-clean full native build; full **1352/1352
  CTest**; full **1391 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-47 — early termination releases runtime ownership (COMPLETE AVUI-RUN-025/026/030/035 HARDENING)

- The direct `CREATED`/`VALIDATING → TERMINATED` path correctly skipped
  terminal restoration, but both runtimes also skipped queue shutdown
  admission and root-scope teardown. A pre-start scoped cleanup could remain
  live after the absorbing state, queued input/provider work remained
  drainable, and new ordinary messages were still accepted by a terminated
  application.
- Early shutdown now records its reason, rejects and discards ordinary work,
  cancels the root, closes widget workers, terminates/removes constructed
  Views, and tears down all scoped ownership before publishing `TERMINATED`.
  It still executes no terminal restoration step because acquisition never
  happened. Failures in reason hooks, View cleanup, scope cleanup, or the
  final observer are recorded without suppressing the remaining release path.
- Mirrored tests cover both pre-start states, root cleanup execution, closed
  scope ownership, admitted-work discard, and rejection after termination.
  Verification is green: warning-clean full native build; full **1353/1353
  CTest**; full **1392 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-48 — stable lifecycle callback delivery (COMPLETE AVUI-API-001/002, AVUI-RUN-025/026 HARDENING)

- Native lifecycle observers and step hooks were iterated from live vectors.
  A callback that registered or removed another callback could invalidate the
  active iteration. Python already delivered both callback types from stable
  snapshots.
- C++ now snapshots lifecycle observers and the selected step-hook batch before
  invoking them. Reentrant mutations take effect on the next delivery, while a
  hook removed during the current delivery still receives that current batch.
- Direct native `Application` construction now rejects an empty application ID
  before constructing dependent runtime services. Empty observers, step names,
  and hooks are also rejected before registration, matching Python's existing
  public-input checks. Mirrored regressions cover invalid inputs and reentrant
  callback mutation in both realizations.
- Verification is green: warning-clean full native build; full **1356/1356
  CTest**; full **1395 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-49 — stable command and routed-event callbacks (COMPLETE AVUI-CMD-001…004, AVUI-EVT-006 HARDENING)

- Native command lifecycle observers and routed event handlers were still
  delivered from live vectors. A callback could add or remove a registration
  while that vector was being traversed, invalidating native iteration. Python
  already used snapshot delivery in both paths.
- Command events now copy the current observer batch before fan-out. Routed
  events copy the handler batch at each capture node, target phase, and bubble
  node, matching Python's phase-local semantics: removals cannot suppress a
  callback already in the current phase, while mutations affect the next phase
  or event.
- Native command observers now reject empty callbacks. Native event handler
  registration rejects empty patterns and callbacks before allocating an ID,
  matching Python. Mirrored regressions mutate registrations during delivery
  and prove exact current-versus-next-event behavior.
- Verification is green: warning-clean full native build; full **1358/1358
  CTest**; full **1397 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-50 — command selection owns its callback (COMPLETE AVUI-CMD-001/002 HARDENING)

- Native invocation selected a pointer into the live handler vector, then
  emitted `command.invoked` before calling it. A lifecycle observer removing
  that selected handler invalidated the pointer; registration from an
  enablement predicate could likewise invalidate an active selection/query
  traversal. Python retained the selected object but did not yet define
  mutation timing for enablement iteration.
- Both runtimes now select and query against stable handler snapshots. Once an
  invocation selects a handler, observer-side registration changes cannot
  invalidate or replace it; they affect the next invocation. Native handler
  registration also rejects an empty callback before consuming an ID.
- Mirrored regressions remove the selected handler from the
  `command.invoked` observer, prove the current invocation completes exactly
  once, and prove the following invocation sees the removal.
- Verification is green: warning-clean full native build; full **1359/1359
  CTest**; full **1398 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-51 — self-replacing callback slots remain alive (COMPLETE AVUI-CMD-001, AVUI-EVT-006/007 HARDENING)

- Several native single-callback slots invoked their stored `std::function`
  directly. A command event sink, router journal, diagnostic sink, or default
  key action that cleared/replaced itself could destroy its own closure while
  still executing. Python retains the evaluated callable for the duration of
  the call and was already memory-safe.
- Native delivery now copies each callable before invocation. Router journal
  fan-out uses one helper across normal, direct, emergency, and pointer paths;
  diagnostics and widget-type default keys follow the same ownership rule.
  Empty native default-key callbacks remove the mapping, and empty widget type
  names fail before mutation, matching Python.
- Mirrored regressions detach the command event sink, router journal,
  diagnostic sink, and default-key action from inside their own callbacks and
  prove the current delivery completes once while later delivery observes the
  removal.
- Verification is green: warning-clean full native build; full **1361/1361
  CTest**; full **1400 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-52 — render/layout/property sinks retain delivery ownership (COMPLETE AVUI-STA-003/006, AVUI-LAY-006/009, AVUI-REN-007 HARDENING)

- The remaining native single-callback delivery seams in the semantic core
  invoked their stored `std::function` directly. Property invalidation and
  diagnostics, layout oscillation/collapse reporting, and committed-frame
  observation could therefore destroy an executing closure when a sink
  detached or replaced itself. Python was memory-safe but now expresses the
  same explicit local-snapshot rule.
- Both realizations retain the evaluated callback for each delivery. Mutation
  becomes visible to later invalidations, diagnostics, layout reports, or
  frames without changing the callback already in flight. Collapse delivery
  snapshots per collapsed widget, preserving the existing rule that removal
  on one report suppresses later reports in the same run.
- Mirrored regressions detach every affected sink from inside its callback,
  prove the current notification completes once, and prove later eligible
  notifications observe the removal.
- Verification is green: warning-clean full native build; full **1365/1365
  CTest**; full **1403 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with locally reproducible implementation gaps. CI remains
  explicitly out of scope at the owner's request.

### M5b-53 — dynamic focus/view/sequence providers retain delivery ownership (COMPLETE AVUI-REN-007, AVUI-EVT-006, AVUI-FOC-006 HARDENING)

- The last runtime-configurable native providers in the interaction/render
  path were still invoked from their owning `std::function`: frame sequence
  source, router active-view provider, and focus event/diagnostic delivery.
  Replacing one from inside itself could destroy the running closure. Python
  was memory-safe but now makes the same snapshot timing explicit.
- Both realizations retain each evaluated provider for the current call.
  Replacement becomes visible on the following frame, key context, focus
  event, or diagnostic. Native frame-pipeline configuration now also rejects
  an empty sequence source before losing the valid existing provider.
- Mirrored regressions replace the frame sequence source during sequence
  allocation, clear the view provider while producing a command context, and
  detach focus delivery/diagnostics during their own calls. Current and next
  values are asserted exactly.
- Verification is green: warning-clean full native build; full **1367/1367
  CTest**; full **1405 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: return to broader non-spec-gated runtime/provider gaps; the mutable
  callback-lifetime audit is complete. CI remains explicitly out of scope at
  the owner's request.

### M5b-54 — native timers are lifecycle-scope owned (COMPLETE AVUI-RUN-035/037/038 HARDENING)

- Python timers already registered cleanup with an explicit/default lifecycle
  scope, but the native scheduler had no scope parameter. Native timers could
  therefore survive the teardown boundary that owned their work even though
  AVUI-RUN-035 requires every timer to belong to exactly one scope.
- Native `Scheduler` now assigns every one-shot/repeating timer to an explicit
  scope or its default application scope. Standalone schedulers own an internal
  application scope; `Application` wires its root scope as the default. Scope
  teardown removes pending timers, while cancellation or scope destruction
  suppresses callbacks already admitted to lane 3. Scheduler destruction
  detaches live cleanup registrations and lifetime-guards any cleanup that is
  already unwinding.
- Native debounce/throttle helpers now accept an optional scope, reject
  non-positive windows/intervals, invalid edge values, and empty callbacks,
  and suppress their already-queued internal closures after helper destruction.
  Timer APIs reject negative deadlines/delays, non-positive intervals, empty
  callbacks, torn-down scopes, and deadline overflow before retaining work.
- Shutdown admission now drops rejected widget unmount-hook batches instead of
  trying to arm an impossible recovery timer after root teardown. This keeps
  the host's ordered unmount path complete while preserving normal transient
  Internal-lane recovery before shutdown.
- Verification is green: warning-clean full native build; full **1376/1376
  CTest**; full **1405 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: pass narrower provider, binding, command, View, and widget scopes into
  their existing native timer registrations where those components already own
  a lifecycle scope. The application-root default is safe, but narrower
  ownership will make teardown earlier and more local.

### M5b-55 — data timers use component scopes (COMPLETE AVUI-RUN-035, AVUI-DAT-003/028/039 HARDENING)

- Native provider and binding timers previously inherited the scheduler's safe
  application-root default even though those components already owned narrower
  provider/binding lifecycle scopes. Their manual stop/detach paths cancelled
  pending IDs, but the scheduler could not enforce the local ownership boundary
  itself or suppress an admitted firing on scope cancellation alone.
- Provider polling, retry/probe, stale deadlines, callable/file/command worker
  timeouts, command-stream restarts, timer ticks, test steps, channel recovery,
  and provider-manager fan-out recovery now register against the exact provider
  scope. A protected provider accessor keeps this uniform across every concrete
  acquisition engine.
- `BindingServices` now carries an optional scope. `BindingEngine` creates the
  per-binding scope before construction and injects it, so initial freshness
  timers plus later window, pump-recovery, managed-transform timeout, and stale
  timers are locally owned from their first observable action. Direct bindings
  may inject the same ownership explicitly and otherwise keep the safe scheduler
  default.
- New native regressions prove that provider-scope cancellation suppresses a
  live repeating tick before provider teardown, provider teardown removes that
  timer, and an explicit binding scope removes a pending window deadline without
  touching the application root.
- Verification is green: warning-clean full native build; full **1378/1378
  CTest**; full **1405 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue narrower timer ownership through View/worker supervision and
  widgets where an existing lifecycle scope is available; leave genuinely
  application-wide services on the root default.

### M5b-56 — widget timers use widget/View scopes (COMPLETE AVUI-RUN-035, AVUI-WID-001/034 HARDENING)

- Native widget timers still inherited the application scheduler's root scope
  even after mount had assigned an exact widget scope. Widget destruction and
  unmount paths manually cancelled stored IDs, but scope cancellation alone
  could not suppress an admitted animation/deadline firing at the scheduler
  boundary.
- Every native widget timer now passes `widget_scope()`: Label marquee,
  ProgressBar animation, button confirmation/watchdog warnings, list/menu
  typeahead reset, table sort/overflow deadlines, notification expiry,
  AgentComposer completion/submission timeouts, and agent graph/tool duration
  refresh. WidgetTree hook-batch recovery uses the tree's parent View scope.
- Widget-worker completion deadlines now use the task's supplied widget scope,
  matching the completion's existing cancellation/lifetime check. Teardown
  removes the deadline immediately instead of retaining it until completion or
  timeout.
- Native regressions prove a mounted widget's scope cancellation suppresses a
  due repeating marquee callback, widget teardown removes that timer, and task
  scope teardown removes a live widget-worker completion deadline while still
  suppressing late delivery.
- Verification is green: warning-clean full native build; full **1379/1379
  CTest**; full **1405 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: design View/worker-supervisor scope ownership carefully. Worker
  terminate/kill grace timers must remain live until process reaping even when
  presentation scope teardown has begun, so they must not be mechanically tied
  to the same cancellation boundary.

### M5b-57 — View activity and worker reaping use separate scopes (COMPLETE AVUI-RUN-017/027/035 HARDENING)

- Every registered View now owns a real presentation child scope in both C++
  and Python. Application registries create those scopes beneath the root;
  standalone registries retain an internal application owner. View WIP timers
  use the presentation scope, termination cancels it immediately, and
  end-of-frame removal tears it down while still aggregating cleanup failures.
- Worker supervision deliberately splits ownership at the process boundary.
  Handshake deadlines, heartbeat ticks, and restart backoff use the affected
  View's presentation scope. A View-scope cleanup stops the worker, cancels
  pending restart activity, and is lifetime-safe if the supervisor closes
  first.
- CONTROL/terminate/kill watchdogs use separate supervisor-owned per-worker
  reaping scopes. They therefore remain live after View teardown and even after
  the application presentation scope is cancelled, preserving the mandatory
  graceful-exit → terminate → kill escalation instead of stranding a child.
  Supervisor close cancels those timers, force-closes remaining transports, and
  tears down the reaping tree.
- Mirrored regressions prove that a cancelled View scope suppresses an already
  due callback, end-of-frame teardown removes pending View/restart timers,
  worker backoff cannot respawn after View removal, and terminate/kill grace
  timers survive presentation-scope teardown through exit delivery.
- Verification is green: warning-clean full native build; full **1382/1382
  CTest**; full **1408 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: leave the live-theme watcher on the application root because it is
  genuinely application-wide, then return to the next non-spec-gated runtime
  or provider gap identified by the progress matrix.

### M5b-58 — declarative View ownership and ordered widget shutdown (COMPLETE AVUI-RUN-027/030/031, AVUI-WID-003, AVUI-CFG-027/028 HARDENING)

- The C++ declarative host no longer creates a parallel raw View scope. Every
  constructed View is registered with the Application registry, the selected
  View is activated during startup, View events use the host's direct event
  path, and mounted widget scopes descend from the registry-owned selected
  View scope.
- Application shutdown now runs host `unmount_tree` hooks while View/widget
  scopes are still alive, then unconditionally terminates/removes Views and
  tears down the root scope. Concrete unmount failure is retained without
  skipping scope finalization, restoration, or the absorbing `TERMINATED`
  transition. Early pre-acquisition shutdown reuses the same finalizer.
- C++ and Python WidgetTree managed shutdown synchronously delivers every
  unmount hook on the writer after ordinary admission closes, empties all
  roots/overlays, disposes descendants before parents, and tears down every
  widget scope. Hook, dispose, and scope-cleanup failures are accumulated and
  reported only after structural cleanup completes. A throwing unmount hook
  still cancels its widget scope. Native explicit subtree disposal now matches
  Python's recursive child-first behavior.
- Destructor-driven user hooks were deliberately rejected: callback captures
  may have shorter lifetimes than a locally declared tree. Unmanaged tree
  destruction retains its safe detach/drop behavior; the managed Application
  path performs reportable lifecycle cleanup while the runtime graph is live.
- Verification is green: warning-clean full native build; full **1384/1384
  CTest**; full **1411 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: close the ordinary owner-unmount edge for framework-owned dependent
  overlays without changing the public asynchronous unmount contract.

### M5b-59 — framework-owned overlay lifecycle completion (COMPLETE AVUI-WID-003, AVUI-REN-013, AVUI-FOC-004 HARDENING)

- Ordinary owner unmount previously removed dependent overlays structurally
  and discarded their ownership immediately. Their queued unmount tokens then
  expired, `on_dispose` never ran, and widget scopes could remain only partly
  closed. C++ and Python hook batches now retain those framework-owned roots
  until the batch completes.
- Retained overlays deliver asynchronous `on_unmount` in preorder, then
  `on_dispose` and scope teardown child-first. Hook, dispose, and scope errors
  are collected without skipping later callbacks; one failure preserves its
  original exception shape and several failures use the runtime's aggregate.
  The explicitly requested owner still returns to its caller in `DISPOSING`
  and remains caller-owned.
- Multiple owned overlays close in reverse root/overlay-stack order, topmost
  first, rather than native hash-map order or Python insertion order. This
  keeps intermediate focus restoration deterministic while the invoker is
  still mounted. Python's non-draining `WidgetTree.close()` also detaches in
  reverse mount order and returns all roots in original order, so a live owned
  overlay is never silently consumed by unmanaged close.
- Mirrored hostile-callback tests prove strong retention, exact hook/dispose
  ordering, complete scope teardown, failure aggregation, and topmost-first
  behavior. Verification is green: warning-clean full native build; full
  **1386/1386 CTest**; full **1414 Python tests passed with 18 existing platform
  skips**; Ruff over project Python/examples; strict mypy over 167 package
  files; and clean diff checks. No CI or workflow file was touched.
- Next: exercise retained-overlay finalization through Internal-lane rejection,
  scheduler recovery, shutdown admission, and bounded-backlog drop before
  returning to the next broader ungated code audit.

### M5b-60 — lifecycle batches survive queue discard and pressure (COMPLETE AVUI-WID-003, AVUI-RUN-030/031 HARDENING)

- Accepted lifecycle messages previously held the only strong reference to
  their hook batch. Application shutdown closes ordinary admission and clears
  Internal-lane messages before the declarative host unmounts its tree, so an
  accepted-but-discarded batch could destroy a retired dependent overlay
  without delivering `on_unmount`, `on_dispose`, or complete scope teardown.
  Recovery-pending batches had the same risk when their View scope cancelled
  the retry timer.
- C++ and Python WidgetTree now track every live hook batch from first post
  until finalization. Managed shutdown cancels recovery, snapshots that owned
  set, runs only still-relevant unmount hooks with full error aggregation,
  counts obsolete mount/show/etc. deliveries as dropped, finalizes all retired
  roots, and then synchronously unmounts/disposes the remaining mounted roots.
  Stale queue messages are harmless because their finalized batch has no
  remaining delivery.
- Shutdown-admission rejection now drops a batch immediately in both the
  original post and scheduled recovery paths. It never arms another retry
  against the closed queue. The fixed 512-batch recovery bound remains hard;
  overflow drops hook delivery with accounting but immediately disposes any
  framework-owned retired overlay, so bounded pressure cannot strand scope or
  ownership.
- Mirrored native/Python regressions cover accepted-message discard, hostile
  cleanup aggregation, recovery-pending shutdown with timer cancellation,
  direct shutdown-admission rejection, and recovery-backlog overflow.
  Verification is green: warning-clean full native build; full **1390/1390
  CTest**; full **1418 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue the broader code-local audit for concrete, non-spec-gated
  queue-mediated ownership gaps. CI remains deferred by explicit request.

### M5b-61 — queued tag/style services are lifetime-safe (COMPLETE AVUI-TAG-013, AVUI-STY-007, AVUI-REN-010 HARDENING)

- The native queue-facing `TagIndex` and `StyleEngine` helpers captured raw
  service pointers. If an embedding destroyed either service after the queue
  accepted its Internal-lane callback but before drain, the callback could
  dereference freed storage. Python closures retained their corresponding
  service object, so this was also a native-only safety mismatch.
- Both native services now own a weak-observable lifetime token declared after
  their operational state, making accepted callbacks inert before member
  destruction begins. They are explicitly non-copyable/non-movable because
  their caches/indexes and queued work have one stable service identity. The
  existing single-writer ordering and `PostResult` contract are unchanged.
- The optional non-owning `DamageSet` passed to a queued theme change has its
  own object-identity token. Copy/move construction creates a distinct token;
  assignment keeps the target token, preserving normal value semantics while
  queued observers continue to refer to the same target object. If that target
  expires, a live engine still installs the theme, clears caches, and bumps its
  epoch without touching freed damage storage.
- Native regressions poison a tag node after destroying the accepting index,
  destroy a style engine before drain, and destroy only the queued damage
  target while keeping the engine live. Verification is green: warning-clean
  full native build; full **1393/1393 CTest**; full **1418 Python tests passed
  with 18 existing platform skips**; Ruff over project Python/examples;
  strict mypy over 167 package files; and clean diff checks. No CI or workflow
  file was touched.
- Next: continue the queue-capture audit for concrete external non-owning
  targets in the remaining runtime helper APIs. CI remains deferred by
  explicit request.

### M5b-62 — remaining mutable callback slots retain delivery ownership (COMPLETE AVUI-RUN-006/027, AVUI-DAT-001…009, AVUI-WID-007…032 HARDENING)

- Five native replaceable callback seams still invoked their owning
  `std::function` directly: the ProviderManager state observer, ViewRegistry
  full-damage sink, RuntimeSession pause/reacquired/resume hooks,
  CommandPalette model refresh, and Table binding-filter observers. A callback
  that cleared or replaced its own registration could therefore destroy the
  callable while its invocation was still active.
- Each delivery now copies the selected callable before invoking it. Mutation
  takes effect at the next applicable delivery point; RuntimeSession snapshots
  each suspension phase separately, preserving the existing rule that an
  earlier phase may replace a later hook for the same suspension cycle.
  Python uses explicit local snapshots for the corresponding single slots;
  Table already had equivalent local ownership there.
- Mirrored regressions cover self-removal/replacement at all five seams.
  Native tests additionally hold a callback-only lifetime sentinel and prove
  it remains live until the callback returns, then expires immediately.
- Verification is green: warning-clean full native build; full **1398/1398
  CTest**; full **1423 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with concrete, reproducible, non-spec-gated product
  defects. Any new replaceable callback slot must retain a per-delivery
  snapshot by construction.

### M5b-63 — Canvas and composer extensions retain active callbacks (COMPLETE AVUI-WID-026/032/034, AVUI-AGT-006 HARDENING)

- Native CanvasWidget selected its in-code measure and paint callbacks by
  pointer into the widget's mutable callback storage. Either callback could
  call `clear_paint_callback()` or install another renderer and invalidate the
  pointer while it was executing. The Python realization already retained the
  evaluated callable through normal reference semantics.
- Native measure and paint now copy the active registered or in-code callback
  before invocation. A self-clearing measure still returns its selected size;
  a self-clearing paint still completes its bounded local draw and dropped-
  write accounting. Later layout/paint uses the replacement state.
- AgentComposer's replaceable submission handler had the same native
  self-destruction hazard. Both runtimes now snapshot the handler before
  setting pending state and invoking it; replacement affects the next
  submission while the current request keeps its ordinary completion,
  cancellation, deadline, and draft-retention semantics.
- Mirrored regressions exercise self-clearing Canvas measure/paint and a
  self-replacing async submission handler. Native lifetime sentinels prove the
  active callable survives exactly through return.
- Verification is green: warning-clean full native build; full **1400/1400
  CTest**; full **1425 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: continue only with concrete, reproducible, non-spec-gated product
  defects; new extension callback seams must own their active delivery.

### M5b-64 — replaceable registries retain active callbacks (COMPLETE AVUI-API-001/002, AVUI-WID-001…032, AVUI-DAT-001…035, AVUI-AGT-006 HARDENING)

- Native provider/widget factories, transforms, text validators, list/table
  renderers, and composer completion adapters previously invoked a callable
  through mutable registry storage. An active callable could override or
  remove its own registration and destroy that storage before returning.
- Every affected native call site now copies the selected callable before
  invocation. Python uses the same explicit selection rule where the registry
  object was previously dereferenced at the call expression. Mutation is
  visible on the next lookup and never changes the in-flight result.
- Direct regressions cover zero-argument and configured widget factories,
  provider factories, transforms, validators, list renderers, both Table
  renderer paths, and self-removing completion adapters.
- Verification is green: warning-clean full native build; full **1406/1406
  CTest**; full **1428 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.
- Next: prioritize whole user-visible capability slices and only take further
  hardening work when backed by a concrete reproduction.

### M5b-65 — inert static safe mode (PARTIAL AVUI-AGT-024, AVUI-CLI-001/002/007/008)

- `avui-run CONFIG --safe-mode` and the Python `avui run` bridge now execute
  the full composition, structural, registry, semantic, security, and
  construction-plan pipeline under forced inspect-only authority while
  preserving an optional profile override.
- A valid plan produces a bounded static report containing application/profile
  identity, executable classification, declaration counts, and explicit
  disabled states for providers, commands, plugins, control transports, and
  terminal acquisition. The path returns before process-environment backend
  discovery and before construction of `DeclarativeRuntimeHost`.
- Runtime-only flags and explicit trust cannot be combined with safe mode;
  Python rejects the mutually exclusive render-once spelling before invoking
  native code, and native parsing rejects every incompatible combination.
- Acceptance coverage declares a command provider that would create a marker,
  runs safe mode without a terminal, proves the marker absent, checks the
  complete static output, and verifies stable Python argument forwarding.
- Verification is green: warning-clean full native build; full **1406/1406
  CTest**; full **1430 Python tests passed with 18 existing platform skips**;
  Ruff over changed Python; strict mypy over 167 package files; and clean diff
  checks. No CI or workflow file was touched.
- Remaining AVUI-AGT-024 work is the restore-first crash-report path and its
  redacted report/export contract, still owned by missing file 13.

### M5b-66 — provider-inert plain-text rendering (COMPLETE AVUI-BCK-010 HARDENING)

- `avui-run` previously activated providers in explicit `--render-once` and
  automatic `TERM=dumb` runs despite the documented provider-inert contract.
- Runtime-host construction now disables provider activation for both
  plain-text entry paths while retaining the same validated construction and
  initial frame pipeline.
- Acceptance coverage declares an executable command provider and proves it
  cannot create its marker in either mode, alongside the existing frame,
  ASCII, and terminal-escape assertions.
- Verification is green: full **1406/1406 CTest**; full **1430 Python tests
  passed with 18 existing platform skips**; focused Ruff; and clean diff
  checks. No CI or workflow file was touched.

### M5b-67 — closed, delivery-safe sandbox-hook registry (COMPLETE AVUI-DAT-020 HARDENING)

- The direct native sandbox-hook registry previously accepted empty callables,
  unstable names, and silent duplicate replacement even though declarative
  hook references and the Python API use a closed stable-name contract.
- Native registration now validates the lowercase hyphenated name grammar,
  rejects empty wrappers and duplicate names, and requires an explicit
  replacement flag, matching Python.
- Native application copies the selected wrapper before invocation. A wrapper
  can therefore replace its own registration without destroying the active
  `std::function`; the replacement is observed on the next delivery.
- C++ and Python regressions cover invalid and empty registrations, duplicate
  rejection, explicit in-callback replacement, and original-then-replacement
  delivery order.
- Verification is green: warning-clean full native build; full **1407/1407
  CTest**; full **1430 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.

### M5b-68 — binding-owned widget endpoint adapters (COMPLETE AVUI-DAT-032/033 HARDENING)

- Native `ResolvedBinding` kept widget-source adapters as pointers into the
  mutable `WidgetBindingRegistry`, while only target adapters were copied.
  Re-exposing the source property could redirect an already active binding;
  unregistering it could leave the observer and write-back paths dangling.
- Each native `Binding` now owns both source and target adapters and rewires
  its resolved endpoints to that stable storage before subscribing. Registry
  mutation affects only bindings resolved afterward, matching Python object
  retention.
- Mirrored C++/Python regressions establish a two-way widget binding, replace
  the registry's source adapter with a different widget, and prove both the
  forward update and reverse write-back remain attached to the original
  endpoints without touching the replacement.
- Verification is green: warning-clean full native build; full **1408/1408
  CTest**; full **1431 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.

### M5b-69 — atomic binding subscription construction (COMPLETE AVUI-DAT-032/033, AVUI-RUN-030 HARDENING)

- Native `Binding` construction subscribed the source before observing a
  two-way target. If that later extension callback threw, C++ did not run the
  destructor for the incomplete object and left the accepted source observer
  registered; Python already performed explicit constructor unwind.
- Native construction now catches subscription-stage failure, invalidates the
  shared delivery lifetime, detaches all accepted artifacts, and rethrows the
  original failure. The destructor is explicitly non-throwing and contains
  extension cleanup faults after making retained callbacks inert.
- Mirrored tests install a target adapter whose observer registration fails
  after the source observer is accepted, then prove the original exception,
  zero retained source observers, and no engine insertion.
- Verification is green: warning-clean full native build; full **1409/1409
  CTest**; full **1432 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.

### M5b-70 — closed widget binding endpoint registration (COMPLETE AVUI-DOM-006, AVUI-DAT-032/033 HARDENING)

- `WidgetBindingRegistry` previously allowed a duplicate widget ID to replace
  the object while retaining the old object's exposed property adapters. That
  broke application-wide stable identity and could make later bindings resolve
  a new widget with stale endpoints.
- Both runtimes now reject duplicate endpoint widget IDs. Native registration
  additionally rejects empty IDs, null widgets, empty property/type names,
  missing assign/current callbacks, and unpaired observe/unobserve callbacks
  before any registry mutation.
- Direct tests prove every invalid case is atomic and the one valid endpoint
  remains the only registered identity.
- Verification is green: warning-clean full native build; full **1410/1410
  CTest**; full **1432 Python tests passed with 18 existing platform skips**;
  repository Ruff; strict mypy over 167 package files; and clean diff checks.
  No CI or workflow file was touched.

### M5b-71 — exact widget binding identities (COMPLETE AVUI-DOM-006, AVUI-DAT-032/033 HARDENING)

- `WidgetBindingRegistry` still accepted an arbitrary registry key different
  from the widget's own ID, allowing one widget to appear under multiple
  binding identities despite the application-wide stable-identity contract.
- Both runtimes now reject mismatched keys before registry mutation. Duplicate
  detection remains explicit, and every normal construction path already uses
  the widget's exact ID.
- The binding-owned-adapter regression now removes the original endpoint entry
  after replacing its registry adapter, then proves the established two-way
  binding continues forwarding and writing back through its original source.
- Verification is green: warning-clean full native build; full **1410/1410
  CTest**; full **1432 Python tests passed with 18 existing platform skips**;
  Ruff over project Python/examples; strict mypy over 167 package files; and
  clean diff checks. No CI or workflow file was touched.

### M5b-72 — remove the unimplemented MCP adapter stub (AVUI-CTL-001/002 HONEST BOUNDARY)

- `AVUI_ENABLE_MCP` claimed to build an optional AVUI adapter but only created
  an interface target linked to `cmcp` and tested third-party runtime creation;
  no AVUI control operation, grant, consent, or audit contract existed.
- The false target and smoke test are removed. The vendored dependency remains
  available for future file-10 work, while requesting the old option now fails
  configuration with a direct unavailable/not-implemented error instead of
  producing a deceptively successful build.
- The literal day-one Python placeholder test was replaced by a real contract
  that checks runtime package version metadata against `pyproject.toml`.
- Verification is green: default configuration and warning-clean full native
  build; explicit rejection of `AVUI_ENABLE_MCP=ON`; full **1410/1410 CTest**;
  full **1432 Python tests passed with 18 existing platform skips**; Ruff over
  project Python/examples; strict mypy over 167 package files; and clean diff
  checks. No CI or workflow file was touched.

### M5b-73 — remove the unused confy integration (COMPLETE AVUI-CFG-001…011 DEPENDENCY CLEANUP)

- `AVUI_ENABLE_CONFY` publicly linked `confy-cpp` into `avui_core`, but no AVUI
  production source called that library. Its only conditional test exercised
  third-party defaults, overrides, and dot-path access rather than an AVUI
  behavior. The complete canonical source/composition/validation pipeline has
  long been implemented directly by AVUI.
- The unused option, subdirectory, public link, and third-party-only smoke test
  are removed. Native C++ now finds and links `nlohmann_json` directly alongside
  its existing direct `yaml-cpp` dependency. The old option fails explicitly
  instead of silently recreating a false integration surface.
- The retained `confy` submodules are development reference checkouts only and
  are no longer required by either realization or the build graph.
- Verification is green: explicit rejection of `AVUI_ENABLE_CONFY=ON`; a full
  warning-clean native rebuild with no `confy` target or link reference; full
  **1409/1409 CTest**; full **1432 Python tests passed with 18 existing platform
  skips**; Ruff over project Python/examples; strict mypy over 167 package
  files; and clean diff checks. The one removed native test covered `confy`
  itself, not AVUI. No CI or workflow file was touched.

### M5b-74 — backend-neutral runner survives ANSI/VT removal (COMPLETE AVUI-ARCH-002/003, AVUI-BCK-005/010, AVUI-CLI-001/002 HARDENING)

- `AVUI_BUILD_ANSI_VT=OFF` previously removed `avui-run` entirely even though
  document validation, safe mode, render-once, layout explanation, and most of
  doctor are backend-neutral core capabilities. This broke the independently
  removable-backend boundary and the standalone delivery form.
- `avui-run` is now always built. With ANSI/VT present it retains the existing
  native interactive path; without it, the runner links only `avui_core`, keeps
  every backend-neutral mode, reports headless/ANSI build availability honestly
  in doctor, and rejects only interactive startup with exit 2 before runtime or
  terminal acquisition.
- The default test build compiles a second core-only runner from the same
  sources and exercises help, safe mode, render-once, JSON layout explanation,
  JSON doctor reporting, and escape-free interactive refusal. A POSIX PTY
  acceptance test now also starts the real ANSI/VT runner, waits for its first
  frame, sends the unshadowable F10 quit chord, and proves clean exit plus
  restoration through one complete interactive lifecycle.
- Verification is green: an actual `AVUI_BUILD_ANSI_VT=OFF` configuration
  exposes an `avui-run` target with no ANSI/VT/curses/terminfo link; warning-
  clean full build; full **1409/1409 CTest**; full **1434 Python tests passed
  with 18 existing platform skips**; Ruff over project Python/examples; strict
  mypy over 167 package files; and clean diff checks. No CI or workflow file
  was touched.

### M5b-75 — pure-Python doctor execution (AVUI-PY-001, AVUI-CLI-009 HARDENING)

- `avui doctor` previously found and launched the C++ `avui-run` executable,
  so a pure-Python installation could not use this otherwise backend-neutral
  diagnostic command.
- The Python package now owns the full read-only doctor report: passive
  terminal capabilities, platform backend availability, config/state path
  permissions and ownership, plugin-path hygiene, and standalone secret-
  integration readiness. Stable text and `avui.doctor/v1` JSON output require
  no native executable.
- Tests cover direct CLI operation without a runner, plugin-path ordering,
  degraded `TERM=dumb` reporting, unsafe and missing paths, escape-free output,
  and byte/mode snapshots proving the inspection creates or changes nothing.
- Verification is green: full **1435 Python tests passed with 18 expected
  platform skips**; Ruff over project Python/examples; strict mypy over 168
  package files; and clean diff checks. The native suite was unaffected. No CI
  or workflow file was touched.

### M5b-76 — pure-Python safe mode (AVUI-PY-001, AVUI-AGT-024 HARDENING)

- `avui run --safe-mode` previously forwarded to the C++ executable even
  though the Python package already owned the canonical ten-stage inert
  loading and construction-plan pipeline needed by this mode.
- Safe mode now forces inspect-only/no-shell loading in process and reports the
  validated application, effective profile, executable-artifact
  classification, and declared graph counts directly from the construction
  plan. It does not search for a runner or acquire a terminal.
- The CLI test declares a real command provider whose executable would create
  a marker, makes native-runner lookup fail the test, and proves successful
  escape-free output with no provider side effect.
- The complete CLI suite passes (**32 tests**), alongside Ruff, strict mypy,
  and clean diff checks. No CI or workflow file was touched.

### M5b-77 — complete pure-Python model catalog (AVUI-DAT-024/030/031 HARDENING)

- `ModelKind` and the declarative schema exposed all eight stable model kinds,
  but Python had no `ValidationModel` or `StreamModel` classes. This prevented
  a native Python declarative graph from constructing form validation and the
  bounded stream used by the richer live telemetry example.
- `ValidationModel` now observes an `ObjectModel`, owns deterministic per-field
  validators/errors and validity projection, forwards field writes, emits
  model notifications, and can detach cleanly from its host.
- `StreamModel` now owns the existing bounded `RecordBuffer`, monotonic record
  identities, append/replace/upsert merge semantics, declared-key enforcement,
  malformed/drop accounting, read-only buffer projection, and `rows`/`records`
  binding views.
- Direct tests cover validation transitions/detachment, bounded eviction and
  record sequences, keyless-upsert refusal, keyed replacement with identity
  preservation, malformed accounting, and exact JSON projection. The full
  data-model file passes (**25 tests**), alongside Ruff and strict mypy. No CI
  or workflow file was touched.

### M5b-78 — pure-Python declarative model graph (AVUI-CFG-027/028, AVUI-DAT-030/031)

- Python had the inert stage-10 model dependency order and individual model
  classes but no seam that turned those declarations into an application-owned
  live registry. This was a direct blocker for native Python declarative
  rendering and execution.
- `instantiate_model_graph()` now consumes every declaration exactly once in
  dependency order; constructs scalar, object, keyed-list, selection, tree,
  table, validation, and stream models; applies typed defaults and initial
  records; resolves whole-model hosts; enforces bounded buffers and table
  metadata; and assigns canonical `avui://` addresses through `ModelRegistry`.
- Construction remains inert: it starts no provider and touches no backend.
  Inapplicable fields, wrong hosts, malformed keys/rows, cyclic tree parents,
  non-retainable initial buffers, duplicate/missing order entries, and registry
  failures become path-rich `ModelConstructionError` values.
- Direct graph tests construct and inspect all eight kinds, exercise defaults,
  dependency hosts, buffer eviction, table metadata, typed failures, and exact
  order coverage. The graph plus construction suites pass (**22 tests**), with
  Ruff, strict mypy, and clean diff checks. No CI or workflow file was touched.

### M5b-79 — pure-Python declarative widget forest (AVUI-CFG-027/028, AVUI-WID-001…005)

- `instantiate_widget_forest()` now turns the inert stage-10 widget list into
  detached live View subtrees using an isolated complete built-in registry. It
  applies tags, source provenance, container adapters, table/menu/highlight
  configuration, progress property ordering, typed model injection, dialog
  body slots, exact parent/relation ordering, planned roots, and focus checks.
- Keyed list, table, tree, choice, scalar-progress, and stream-text references
  are type checked against the constructed model graph. Stream-backed text
  views mirror later model updates while construction itself remains provider-
  and backend-inert.
- Direct tests construct all **77 widgets in all seven checked-in declarative
  examples**, inspect nested container/model/property state and live stream
  propagation, and cover wrong keys, parent ordering, and root mismatches.
  Focused tests, Ruff, strict mypy, and diff checks pass. No CI or workflow file
  was touched.

### M5b-80 — pure-Python layout explanation (AVUI-PY-001, AVUI-LAY-010, AVUI-CLI-002)

- `avui explain-layout` no longer locates or launches `avui-run`. It performs
  inspect-only validation, constructs the Python model/widget graph, runs the
  fixed-point layout engine against the deterministic 80×24 headless viewport,
  and emits the stable `avui.layout-explanation/v1` JSON or text projection.
- Bounded style selectors retain the native exit behavior: malformed selectors
  are usage errors, empty matches are content errors, and ancestor context plus
  selected descendants are preserved. Providers and terminal backends remain
  untouched.
- The Python report was compared with the native report for the 14-widget live
  telemetry example: every node, measurement, and arranged rectangle matches.
  Focused CLI/runtime tests, Ruff, and strict mypy pass. At this checkpoint,
  live/render-once `run` was the only remaining Python CLI bridge to the C++
  runner. No CI or workflow file was touched.

### M5b-81 — pure-Python plain-frame execution (AVUI-PY-001, AVUI-REN-007/008, AVUI-BCK-008/010)

- `avui run --render-once` and automatic `TERM=dumb` execution no longer
  locate or launch `avui-run`. They validate with the ordinary trust/profile
  rules, construct and mount the Python model/widget forest, compile the
  default, named-inline, or external theme, run the real frame pipeline against
  the deterministic headless backend, and write one escape-free plain frame.
- The path intentionally keeps providers disabled, matching the native runner:
  a declared command provider cannot execute during one-frame rendering.
  Explicit ASCII and `TERM=dumb` force the ASCII glyph set; ordinary output
  retains the default light Unicode glyphs.
- Direct CLI tests prove native-runner independence, exact 80-column progress
  output, 24-row framing, theme-file selection, dumb-terminal degradation, and
  provider inertness. All seven checked-in YAML examples were also compared
  against `avui-run`: every Python frame is byte-for-byte identical, including
  the 14-widget live telemetry dashboard. Focused tests, Ruff, and strict mypy
  pass. The complete gate is green: **1445 Python tests passed with 18 expected
  platform skips**, Ruff over project Python/examples, strict mypy over 172
  package files, and clean diff checks. At this checkpoint, interactive live
  `run` was the sole remaining Python CLI bridge to C++. No CI or workflow file
  was touched.

### M5b-82 — complete pure-Python declarative graph assembly (AVUI-CFG-027…031, AVUI-DAT-001…040)

- The Python construction layer now turns a validated stage-10 plan into owned
  provider, named-transform, model, widget, binding, command-alias, and keymap
  graphs. Dependencies are resolved in plan order, provider activation remains
  separate from inert construction, aliases are reversible, key conflicts and
  reserved emergency chords are checked, and bindings perform initial sync.
- All core configured provider factories are registered, including static,
  timer, test, command/stream, file, environment, system, HTTP, channel, and
  combined sources. Policy fields, retries, freshness, overlap, dependency
  activation, and reverse-order teardown flow into the existing bounded data
  runtime rather than a parallel implementation.
- Named expressions compile through the bounded transform engine. Explicit
  provider/model/widget endpoints plus supported model shorthands connect to
  the shared binding engine with the declared transform/update/backpressure/
  failure policies. Application commands and aliases resolve through the
  ordinary command registry and router.

### M5b-83 — direct pure-Python interactive runner (COMPLETE AVUI-PY-001)

- `DeclarativeRuntimeHost` owns the complete live application: platform
  backend, terminal session, application/runtime lifecycle, View registry,
  widget tree, focus, tags, styles, layout, frame pipeline, providers,
  bindings, commands, keymaps, input routing, suspend/resume, and cleanup.
- Interactive `avui run` now constructs that host directly. The previous
  `shutil`/`subprocess` runner discovery and `avui-run` bridge are removed;
  validation, doctor, inspection, safe mode, layout explanation, render-once,
  dumb-terminal rendering, and interactive execution are all in-process Python
  paths.
- A real 80x24 PTY run of `examples/hello.yaml` rendered the application and
  its declared static-provider greeting before the first frame, accepted F10
  through the actual input router, exited 0, and restored the cursor. The full
  gate is green: **1464 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **177 package files**, and
  clean diff checks. The native gate remains **1409/1409 CTest** from the last
  C++ change. No CI or workflow file was touched.

### M5b-84 — complete Python declarative widget endpoints (AVUI-DAT-037…040)

- Python graph construction now exposes every schema-declared writable field
  that is not an ordinary reactive `Property`: Stack axis/gap/cross-fill/
  tracks, Dock edges/extents, Overlay placements, ScrollView axes/offsets, and
  Table columns/sort/filter.
- Adapters validate exact JSON shapes, signed integer bounds, canonical layout
  lengths, container enums and placements, table column/sort descriptors, and
  non-negative requested scrolling before calling the existing invalidating
  widget setters. Table's composite filter accepts the specified global string
  or per-column object and observes interactive changes for two-way write-back.
- One fully validated declarative application drives all fourteen endpoints,
  then mutates source models live and writes a changed table filter back to its
  object model. Invalid offset and column assignments fail without mutation.
  The full gate is green: **1465 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **177 package
  files**, and clean diff checks. No CI or workflow file was touched.

### M5b-85 — BindingEngine-owned Python stream TextView shorthand (AVUI-DAT-033/037, AVUI-WID-009)

- A declarative TextView `model` reference is now syntax sugar for an ordinary
  one-way binding from the whole StreamModel projection to a private widget
  endpoint, matching the native host. Widget-forest construction remains inert
  and no longer installs an untracked model subscription or finalizer.
- The projection validates sequence-stamped stream snapshots, renders exact
  bounded JSON records, incrementally consumes evicted record lines while
  preserving retained TextBuffer identities, and appends only the new suffix.
  If the buffer was externally mutated, truncated, or evicted unexpectedly, it
  rebuilds from the authoritative retained model window before continuing.
- Tests cover initial sync, buffer-window eviction without retained-line churn,
  repair after hostile direct buffer mutation, malformed snapshot rejection,
  and model detachment after BindingEngine close. The live-stream example now
  owns six bindings, including both ProgressBar and TextView shorthands. The
  full gate is green: **1466 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **177 package
  files**, and clean diff checks. No CI or workflow file was touched.

### M5b-86 — declarative Python staged interrupt policy (AVUI-RUN-032, AVUI-AGT-016)

- `DeclarativeRuntimeHost` now constructs its `InterruptController` from the
  validated effective `settings.interrupt` policy or an explicit embedding
  override. `app.interrupt` performs real foreground-scope cancellation before
  the configured idle hint and monotonic double-press escalation.
- Escalation uses the mounted tree's ordinary `DialogConfirmationService`.
  Acceptance and last-resort fallback request orderly termination through the
  owned `RuntimeSession`; rejected/unavailable custom services remain explicit.
  The `agent-repl` host installs `Ctrl+\\` at application priority so it
  overrides the framework diagnostic chord and reaches the same controller.
- Host tests cover foreground cancellation and callback delivery, exact idle
  diagnostics, live dialog acceptance, orderly shutdown, unavailable-service
  fallback, disabled/custom policies, embedding override precedence, and the
  agent chord. The adjacent target-FPS lookup now consumes
  `effective_settings` as constructed instead of silently defaulting through a
  nonexistent plan member, and `FramePipeline.target_fps` exposes the effective
  value for inspection.
- The full gate is green: **1469 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, and strict mypy clean over **177 package
  files**. The historical native gate remains **1409/1409 CTest** because this
  slice changes no C++ files. No CI or workflow file was touched.

### M5b-87 — declarative Python managed suspension (AVUI-RUN-006)

- `RuntimeHostConfig.suspension_activity` provides the same deterministic
  embedding seam as the native host. Without an override, `app.suspend` raises
  `SIGTSTP` on POSIX or launches the exact `COMSPEC` executable without shell
  interpolation on Windows; unavailable platform facilities produce a typed,
  path-rich environment error.
- The declarative host installs real `RuntimeSuspensionHooks`. Pause snapshots
  and clears focus scopes before synchronously suspending every mounted widget.
  Reacquisition reapplies the capability profile and application title. Resume
  runs every widget hook and restores focus even if one side fails, after which
  `RuntimeSession` performs its existing clear/full-repair transaction.
  Termination during external activity drops retained suspension state during
  tree teardown instead of retaining mounted widget references.
- A live-host test proves the activity observes `SUSPENDED`, released backend
  ownership, no active focus scope, and suspended label state; it resizes the
  backend and proves capability/viewport, title, widget, and exact focus
  restoration afterward. A platform-seam test proves the Windows default uses
  `COMSPEC` directly. The full gate is green: **1471 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, and strict mypy clean
  over **177 package files**. No CI or workflow file was touched.

### M5b-88 — lifecycle-ordered Python declarative shutdown (AVUI-RUN-030/031)

- The host now stops its provider graph from the application's
  `cancel_providers_workers` step, after new work and root scopes have been
  closed but before widget teardown. Provider cancellation no longer waits
  until `DeclarativeRuntimeHost.close()` after terminal restoration.
- The `unmount_tree` step reverses command aliases and declared keymaps, pops
  every focus scope, detaches the owned dialog confirmation service, and calls
  `WidgetTree.shutdown_unmount_all()` for synchronous unmount hooks, child-first
  disposal, and widget-scope teardown. Each independent cleanup is attempted;
  failures aggregate without skipping the remaining owners.
- The live static-provider host test observes the lifecycle boundaries after
  the host callbacks and proves the provider graph is stopped, command graph is
  absent, focus depth is zero, the mounted preorder is empty, and the former
  root is detached before the session reaches `TERMINATED`. The full gate
  remains green: **1471 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, and strict mypy clean over **177 package files**.
  No CI or workflow file was touched.

### M5b-89 — Python declarative widget service injection (AVUI-CFG-028, AVUI-AGT-008/013…015)

- `RuntimeHostConfig` now accepts the typed validator, clipboard, item-renderer,
  canvas-renderer, agent-completion, prompt-template, tool-action, diff-review,
  and agent-task services already supported by `WidgetTreeConfig`. The host
  type-checks them once and preserves exact service identity in the live tree;
  policy-bearing actions remain owned by the embedding application.
- An optional `composer_editor_activity(draft)` is wrapped as a composer service
  whose callback executes inside `RuntimeSession.suspend_for()`. It therefore
  receives the same terminal release, suspended queue/widget/focus state,
  capability rediscovery, focus restoration, and full frame repair as
  `app.suspend`; the returned text still passes through `AgentComposer`'s exact
  size/control/escape sanitizer and paste-region marking.
- A validated `agent-repl` host test injects six concrete services, proves their
  identity at the tree boundary, invokes `composer.external_editor`, observes
  the released backend and empty focus stack during the callback, and verifies
  sanitized text, paste metadata, running state, and exact composer focus after
  repair. The full gate is green: **1472 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, and strict mypy clean over **177
  package files**. No CI or workflow file was touched.

### M5b-90 — Python declarative construction-service injection (AVUI-CFG-022/028, AVUI-RUN-006)

- `RuntimeHostConfig` now accepts a complete `WidgetRegistry`,
  `RuntimeProviderServices` (provider registry plus factory dependencies), and
  `RuntimeSessionConfig`. Exact runtime types are checked before graph
  construction, and an empty caller registry is preserved rather than replaced
  through truthiness fallback.
- Widget construction uses the supplied registry directly. Provider
  construction preserves the caller's registry, channel hub, secret/sandbox/
  executor/diagnostic services, installs a `ChannelHub` only when absent, and
  deliberately replaces factory tag metadata with the host's live shared
  `TagIndex` type registry. The session receives the caller's batching, idle,
  input-mode, and suspend-frame policy unchanged.
- `RuntimeSession.config` exposes its immutable effective configuration for
  embedding inspection. The managed-composer host test now injects complete
  core registries, a channel/warning provider-service bundle, and a one-event,
  zero-idle, clear-on-suspend session policy; it proves exact identity and the
  blank committed frame during external activity before full repair. The full
  gate remains green: **1472 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, and strict mypy clean over **177 package
  files**. No CI or workflow file was touched.

### M5b-91 — Python declarative lifecycle event bridge (AVUI-RUN-025/026)

- `DeclarativeRuntimeHost` now observes its owned `Application` from
  construction time and emits `app.lifecycle.changed` through
  `EventRouter.dispatch_direct()`. Events target the canonical percent-encoded
  `avui://app/<id>` address and carry exact uppercase `from`/`to` states,
  transition reason, and the originating lifecycle sequence.
- The bridge does not reuse the lifecycle sequence as the event sequence:
  `EventEmitter` allocates the next application-domain sequence, making causal
  order explicit while preserving the original transition identifier in the
  payload. It uses the same event journal seam as provider, command, focus, and
  widget direct events.
- A live host test records the complete normal chain—Created to Validating,
  Starting, Running, Stopping, and Terminated—and verifies direct phase,
  canonical target, exact edges, and causal sequence ordering. The full gate is
  green: **1473 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, and strict mypy clean over **177 package files**. No CI
  or workflow file was touched.

### M5b-92 — shared Python bounded thread executor (AVUI-RUN-040)

- `avui.runtime.ThreadExecutor` now mirrors the native blocking-work executor:
  the default worker count is `min(32, 2 × CPUs)` with a one-worker floor, the
  waiting queue defaults to 256 tasks, and `try_submit()` never blocks or grows
  past that bound. Zero selects each normative default; invalid negative bounds
  fail before worker creation.
- Workers drain accepted tasks during idempotent shutdown. Task exceptions,
  including non-`Exception` failures, are contained and counted without killing
  the worker. Immutable counters expose accepted, skipped, successfully
  completed, and failed calls; pending depth, worker count, capacity, and stop
  state are inspectable.
- Five direct tests cover execution/counters, a deterministically saturated
  queue, default bounds/validation, failure containment followed by successful
  work, and post-shutdown rejection. Focused tests, Ruff, and strict mypy pass.
  The full gate remains the previous **1473 passed / 18 skipped** until the
  active theme-watcher slice completes. No CI or workflow file was touched.

### M5b-93 — pure Python theme loading and watcher runtime (AVUI-CFG-022, AVUI-STY-007)

- The source front end now exposes schema-neutral `parse_data_source()` and
  `load_data_source()` while the existing application entry points layer the
  exact `avui.app/v1` requirement on top. Both paths retain bounded YAML 1.2 /
  JSON parsing, UTF-8 and byte/node/depth limits, diagnostics, environment
  classification, and a stable FNV-1a source fingerprint.
- `compile_theme_document()` and `load_theme_file()` require exact
  `avui.theme/v1`, convert authoring/style diagnostics to the shared config
  shape, honor persistent ASCII override, and return immutable compiled themes
  only when the complete load is error-free. Diagnostic formatting matches the
  native file/line/severity/code presentation.
- `ThemeFileWatcher` owns one application-scoped repeating timer, coalesces
  overlapping polls, loads/compiles through a bounded `ThreadExecutor`, and
  sends only `ThemeLoadResult` back through a replace-coalesced Internal-lane
  message. It counts submissions, saturation skips, unchanged checks, valid
  applies, invalid reloads, and queue rejections; hostile diagnostic sinks are
  contained, last-good state survives failures, requested rescans run after
  completion, and `stop()` clears callbacks so retained completions are inert.
- Four watcher/load tests plus the ten existing source tests pass with Ruff and
  strict mypy. No CI or workflow file was touched.

### M5b-94 — Python declarative external-theme integration (AVUI-CFG-022, AVUI-STY-007)

- `DeclarativeRuntimeHost` resolves named and direct external theme paths,
  performs the bounded initial load before backend startup, and attaches one
  application-scoped `ThemeFileWatcher` only after successful host
  construction. Inline and built-in themes remain inert and allocate no worker.
- The watcher starts at `enter_event_loop`, applies valid compiled themes
  through the style engine's atomic epoch change, requests full frame damage,
  and stops at `cancel_providers_workers` before widget teardown. Its private
  executor is closed with the host; an injected executor remains caller-owned.
- Host tests prove construction-time inertness, persistent ASCII selection,
  invalid-file last-good preservation, later recovery and epoch advance,
  diagnostics/counters, shutdown ordering, injected-executor ownership, and
  environment-classified initial read failure. The provider-inert one-frame
  renderer now shares the bounded loader rather than maintaining a separate
  YAML path. The full gate is green: **1484 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, and strict mypy clean over **179
  package files**. No CI or workflow file was touched.

### M5b-95 — Python declarative View event bridge (AVUI-RUN-027)

- `DeclarativeRuntimeHost` now subscribes its owned `ViewRegistry` to
  `EventRouter.dispatch_direct()`, matching the native runtime host. It forwards
  the registry's already canonical immutable events rather than allocating a
  second sequence or rebuilding their payloads.
- The live lifecycle test now proves the selected View's exact
  `INACTIVE→ACTIVE` startup and `ACTIVE→TERMINATED` shutdown edges, their
  `view.activated`/`view.terminated` named companions, direct phase, canonical
  percent-safe View address, and unchanged event/payload sequence through the
  shared journal. Focused host tests, Ruff, and strict mypy are green. No CI or
  workflow file was touched.

### M5b-96 — Python declarative layout diagnostic events (AVUI-LAY-006/009)

- `DeclarativeRuntimeHost` attaches both `LayoutEngine` diagnostic sinks. A
  bounded-settle failure emits `layout.oscillation` with the engine's complete
  epoch/pass/participant samples; a once-per-geometry-epoch collapse emits
  `widget.collapsed` with widget ID and geometry epoch.
- Collapse delivery resolves a mounted widget to its canonical declarative
  address and safely leaves the target empty if the ID disappeared before the
  diagnostic. Both records use the host emitter and ordinary direct route.
- A live-host test proves event order, direct phase, complete oscillation data,
  widget identity/epoch, and exact canonical collapse target. Focused host
  tests and the full gate are green: **1485 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, and strict mypy clean over **179
  package files**. No CI or workflow file was touched.

### M5b-97 — Python declarative event-channel publication (AVUI-EVT-013)

- `DeclarativeRuntimeHost` now owns or preserves exactly one `ChannelHub` and
  passes that same instance into provider factories. Its central direct and
  routed publication helpers send the router-delivered immutable event to the
  hub without allocating another event, timestamp, or sequence.
- Application, View, provider, command, layout, focus, and widget events now
  share the native host path. Routed focus/widget events retain the mounted
  `Widget` as their `TaggableNode` origin, enabling combined selectors such as
  `focus.in@#quit`; direct records retain no synthetic origin. The router
  journal sees the same event object as channel subscribers.
- A live-host test covers injected-hub identity, View/focus/widget/command
  delivery, tag-filtered origins, event-object identity, and root-scope
  subscription teardown. `examples/python/runtime_event_channels.py` is an
  executable headless consumer showing the same end-to-end API. The full gate
  is green: **1486 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python` and the new example, and strict mypy clean over **179
  package files**. No CI or workflow file was touched.

### M5b-98 — failure-resilient Python declarative host close (AVUI-RUN-030/031)

- `DeclarativeRuntimeHost.close()` now marks ownership closed once, attempts
  every independent teardown in reverse responsibility order, and clears hook,
  command-graph, keymap, confirmation, suspension, and widget-suspension state
  even when an injected cleanup raises.
- A single failure is re-raised unchanged; multiple failures are returned as
  one `BaseExceptionGroup` only after session/terminal, watcher, bindings,
  providers, and tree cleanup have all been attempted. Repeated close remains
  inert after either success or failure.
- A live-host test injects simultaneous binding/provider cleanup failures after
  performing their real cleanup, proves the tree owner still runs, confirms
  terminal restoration and application termination, verifies both original
  errors and exact attempt order, and verifies idempotence. The full gate is
  green: **1487 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, and strict mypy clean over **179 package files**. No CI
  or workflow file was touched.

### M5b-99 — exception-safe Python declarative host construction (AVUI-RUN-030/031)

- Public construction is now a thin guard around the unchanged typed
  initializer. Any failure invokes a partial-owner unwind that inspects only
  successfully assigned resources and closes watcher, host hooks, command/
  keymap ownership, session claim, confirmation attachment, tree, bindings,
  providers, and finally the application root in reverse dependency order.
- A clean unwind re-raises the original construction error unchanged. Cleanup
  failures cannot stop later owners; they are appended after the construction
  error in one `BaseExceptionGroup`. Caller-injected registries, factory
  services, executor, and inert backend remain caller-owned.
- A deterministic late-hook failure test reaches a fully built tree and live
  session claim, injects an additional provider-unwind failure, and proves the
  exact attempt order, both original errors, empty application hooks/Views,
  released session ownership, terminated/torn-down application scope, and zero
  backend acquisition/restoration calls. The existing missing-theme test also
  proves a clean earlier unwind preserves its typed `RuntimeHostError`.
  The full gate is green: **1488 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, and strict mypy clean over **179 package
  files**. No CI or workflow file was touched.

### M5b-100 — deterministic Python declarative model-graph close (AVUI-DAT-015…034, AVUI-RUN-030)

- `RuntimeModelGraph` now records exact construction/dependency order and owns
  an idempotent close state. It detaches `SelectionModel` and `ValidationModel`
  host subscriptions in reverse order, attempts every dependent, and preserves
  one original error or aggregates several only after all close attempts.
- Model-graph construction closes an unregistered selection immediately when
  its initial key declaration is invalid, closes any closeable model rejected
  by registry attachment, and closes the accumulated graph if a later model or
  order invariant fails. A cleanup fault is reported after the original graph-
  construction error rather than replacing it.
- Normal `DeclarativeRuntimeHost.close()` and failed-construction unwind now
  close the model graph after widgets/bindings/providers and before application
  ownership ends. Tests prove host mutations no longer reach closed selection/
  validation projections, invalid selection construction detaches immediately,
  graph close idempotence/order, normal host closure, and partial-host unwind
  ordering. The full gate is green: **1490 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, and strict mypy clean over **179
  package files**. No CI or workflow file was touched.

### M5b-101 — exception-safe Python provider ownership (AVUI-DAT-001…010, AVUI-RUN-030)

- `instantiate_provider_graph()` now closes its accumulated graph if a later
  declaration, order entry, or factory fails. A provider returned by a factory
  but rejected before manager registration is stopped immediately. Graph,
  manager, and provider close paths are idempotent and terminal.
- Provider stop attempts timer, scope, provider-hook, and final-transition
  cleanup even if one step raises. `ProviderManager` stops every registered
  provider and clears fan-out timers, mailboxes, observers, and subscribers
  before reporting one original failure or the complete failure group.
- Tests cover late factory failure, rejection of the current factory result,
  simultaneous construction/cleanup faults with stable ordering, terminal
  graph close, and manager cleanup across a hostile provider hook. The full
  gate is green: **1495 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **179 package files**, and
  clean diff checks. No CI or workflow file was touched.

### M5b-102 — exception-safe Python widget-forest ownership (AVUI-WID-001…005, AVUI-RUN-030)

- `RuntimeWidgetForest` now adopts a factory result before validating its
  identity, type, live configuration, or planned attachment. Any later failure
  closes the forest in reverse preorder, so descendants, later siblings, and
  parents are disposed deterministically even after a parent hook partially
  attached the current child.
- Detached inert widgets have a terminal cleanup path that invokes their
  disposal hook, releases constructor-time model/buffer observers, severs the
  unmounted structure, and reaches `DISPOSED` even when the hook raises. A clean
  unwind preserves the original construction exception; cleanup faults follow
  it in a `BaseExceptionGroup`.
- Normal and failed declarative-host cleanup close the forest after tree
  ownership. Tests cover late factory failure, a bad returned identity, partial
  attachment, simultaneous factory/disposal faults, idempotent child-first
  close, and host integration. The full gate is green: **1500 Python tests
  passed with 18 expected platform skips**, Ruff clean over `python`, strict
  mypy clean over **179 package files**, and clean diff checks. No CI or
  workflow file was touched.

### M5b-103 — failure-resilient Python command graph close (AVUI-CMD-001…004, AVUI-RUN-030)

- `RuntimeCommandGraph.close()` now attempts every tracked keymap removal and
  every alias removal in reverse registration order, clears ownership exactly
  once, and only then re-raises one original cleanup fault or their complete
  `BaseExceptionGroup`.
- Failed construction preserves its typed command/keymap error. If graph close
  also fails, the construction error remains first and cleanup errors follow;
  a second close is inert after either result.
- Tests inject simultaneous keymap and alias removal faults while performing
  the real removals, and separately combine a reserved-key construction error
  with a hostile cleanup. Both prove no registered route survives. The full
  gate is green: **1502 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **179 package files**, and
  clean diff checks. No CI or workflow file was touched.

### M5b-104 — failure-resilient Python binding ownership (AVUI-DAT-032…034, AVUI-RUN-030)

- `Binding.detach()` now clears every provider/model/widget subscription and
  every worker/stale/window/recovery timer before reporting cleanup failures.
  Handles become terminal before callbacks run, so reentrant or repeated detach
  cannot repeat a failed external cleanup.
- `BindingEngine.remove()` and `close()` attempt binding detach, binding-scope
  teardown, and owned transform-executor shutdown independently, clear graph
  ownership once, and aggregate only afterward. Failed managed-binding addition
  rolls back its new executor both after subscription failure and after root-
  scope rejection.
- Declarative graph construction preserves the typed construction error ahead
  of any engine-close fault. Six tests cover partial constructor cleanup,
  managed-add rollback, scope rejection, multiple hostile unsubscribes/scopes/
  executor shutdown, terminal idempotence, and declarative unwind. The full
  gate is green: **1508 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **179 package files**, and
  clean diff checks. No CI or workflow file was touched.

### M5b-105 — failure-resilient Python theme-watcher close (AVUI-CFG-022, AVUI-STY-007, AVUI-RUN-030)

- `ThemeFileWatcher.close()` marks ownership closed once, disables callbacks,
  attempts timer cancellation and owned `ThreadExecutor` shutdown independently,
  and reports one original fault or their complete group only after both.
- Caller-injected executors remain caller-owned even when timer cleanup fails.
  Starting after close is rejected, while scheduler registration failure resets
  the one-shot start claim so the same watcher can retry safely.
- Three tests inject simultaneous real timer/executor cleanup faults, verify
  injected-executor ownership under failure, and prove retry after failed timer
  registration. The full gate is green: **1511 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI or workflow file was
  touched.

### M5b-106 — failure-resilient Python RuntimeSession ownership (AVUI-RUN-029…031)

- `RuntimeSession` cleanup now snapshots and clears its hook ownership before
  callbacks, attempts all step-hook removals, releases the application-session
  claim, and clears the View full-damage sink before reporting any failure.
- Construction failure keeps the originating setup exception first and adds
  cleanup faults afterward. Authorized close becomes terminal before teardown,
  attempts shutdown, async wakeup, and registration cleanup independently, and
  releases retained event/suspension/deferred-event state after either outcome.
- Two hostile-path tests combine real cleanup with injected hook, claim, and
  damage-sink faults, prove that later resources are still released, verify
  stable construction-error ordering, and confirm failed close is idempotent.
  The full gate is green: **1513 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package
  files**, and clean diff checks. No CI or workflow file was touched.

### M5b-107 — detachable Python host event observers (AVUI-API-002, AVUI-RUN-030)

- `Application.add_lifecycle_observer()` and
  `ViewRegistry.add_event_observer()` now return stable integer registrations;
  their matching removal APIs are idempotent and preserve the callback snapshot
  already selected for an active lifecycle transition or View event batch.
- `DeclarativeRuntimeHost` owns both registrations explicitly. Failed
  construction detaches them before application teardown; normal close retains
  legitimate shutdown-event publication through `RuntimeSession.close()` and
  then detaches both before the rest of the graph is released.
- Four tests cover self/removal snapshot semantics, invalid handles, absence of
  post-close delivery, exhaustive hostile detach, terminal idempotence, and
  construction unwind. The full gate is green: **1517 Python tests passed with
  18 expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI or workflow file was
  touched.

### M5b-108 — terminal Python WidgetTree callback ownership (AVUI-WID-003, AVUI-RUN-030)

- Router, FocusManager, and CommandRegistry now expose identity-conditional
  clearing for their singleton diagnostic/delivery/event callback slots.
  `WidgetTree` retains the exact callback objects it installs and clears only
  those objects, so a caller's later replacement survives tree shutdown.
- `WidgetTree.close()` becomes terminal before external cleanup, independently
  attempts scheduler observer/timer removal, router/root notification, every
  root detach, hook-batch release, and all four service callback detachments,
  then replaces its configuration with the queue-only inert form and drops the
  external presentation scope reference before reporting failures.
- Two tests prove owned callback removal, replacement preservation, retained
  service-graph release, four simultaneous real-then-failing callback clears,
  and idempotence after failure. The full gate is green: **1519 Python tests
  passed with 18 expected platform skips**, Ruff clean over `python`, strict
  mypy clean over **179 package files**, and clean diff checks. No CI or
  workflow file was touched.

### M5b-109 — terminal Python declarative-host callback graph (AVUI-API-002, AVUI-RUN-030)

- EventRouter and LayoutEngine now provide identity-conditional removal for
  the View-ID provider and oscillation/collapse sinks. The declarative host
  retains the exact installed objects and therefore removes its callbacks
  without clearing a caller's later replacement.
- The host also retains all five built-in application command-handler IDs and
  removes them in reverse order. Normal close performs this after legitimate
  RuntimeSession shutdown delivery; construction unwind performs it before
  tearing down the partial runtime, with ownership cleared before callbacks in
  both paths.
- Two tests prove exact callback/handler removal, preservation and usability of
  caller replacements, eight simultaneous real-then-failing cleanup callbacks,
  later-owner cleanup, and terminal idempotence. The full gate is green:
  **1521 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI or workflow file was touched.

### M5b-110 — terminal Python InterruptController ownership (AVUI-RUN-030, AVUI-RUN-032)

- `InterruptController.close()` now makes controller ownership terminal before
  cleanup, clears every retained hook and foreground-cancellation callback,
  resets escalation and pending-confirmation state, and releases the retained
  `Application`. Repeated close is inert; operational methods reject late use,
  unregister remains harmless, and a resolver retained by an already-presented
  confirmation cannot request shutdown after close.
- `DeclarativeRuntimeHost` invokes interrupt close during both normal teardown
  and failed-construction unwind. It continues through confirmation, binding,
  provider, tree, model, and application cleanup if interrupt close raises, and
  reports that fault in the established deterministic cleanup order.
- Tests cover retained callback release, stale confirmation resolution,
  post-close behavior, idempotence, normal hostile host close, and partial-host
  unwind. The full gate is green: **1522 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, strict mypy clean over **179
  package files**, and clean diff checks. No CI or workflow file was touched.

### M5b-111 — exception-safe Python WidgetTree setup (AVUI-WID-003, AVUI-RUN-030)

- `WidgetTree` now treats shared-service setup as a transaction. A failure at
  any later setup stage marks the partial tree terminal, removes an acquired
  scheduler reduced-motion observer, clears each exact Router diagnostic,
  Focus delivery/diagnostic, and Command event callback, tears down its owned
  View scope, and drops the retained configuration graph.
- EventRouter now provides identity-conditional FocusManager removal. A tree
  claims that association only when it installed the manager into an empty
  Router slot, clears it during normal close and failed construction, and
  preserves both pre-existing and later caller replacements.
- A hostile construction test performs every real removal and then raises from
  all six cleanup seams. It proves the original late setup error remains first,
  every later owner is still released, and no observer/callback/association
  survives. Existing close coverage now also proves replacement FocusManager
  preservation. The full gate is green: **1523 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI or workflow file was
  touched.

### M5b-112 — terminal Python host singleton callbacks (AVUI-API-002, AVUI-RUN-030)

- `DeclarativeRuntimeHost` now snapshots the exact bound Focus delivery and
  Command event callback objects it installs after tree construction. Its
  shared callback cleanup clears ownership before invoking external services,
  uses identity-conditional removal, and covers both normal close and failed-
  construction unwind.
- Caller replacements survive host close and remain usable. Host-owned slots
  become empty, while five application handlers, Router View-ID provider,
  Layout diagnostic sinks, Focus delivery, and Command event sink are all
  attempted even when every matching removal performs the real cleanup and
  then raises.
- Existing normal-close, hostile-cleanup, replacement, and late-construction-
  failure tests now assert the two singleton slots and their retained objects.
  The full gate is green: **1523 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package
  files**, and clean diff checks. No CI or workflow file was touched.

### M5b-113 — terminal Python composer-editor adapter (AVUI-AGT-006, AVUI-RUN-030)

- `CallbackComposerExternalEditor` now exposes idempotent terminal close,
  releases its callback immediately, and rejects later edits. Edit snapshots
  the selected callback before invocation, so a callback that closes its own
  adapter still completes that one retained delivery and affects only the next
  request.
- The declarative host clears its adapter ownership and closes the adapter only
  after tree/forest consumers are detached and disposed. Normal close and
  failed-construction unwind both apply that ordering; a hostile adapter close
  is aggregated without skipping the model graph or Application shutdown.
- Tests cover self-close snapshot delivery, late rejection, repeated close,
  host callback release, hostile normal teardown, construction unwind, and
  later-owner completion. The full gate is green: **1524 Python tests passed
  with 18 expected platform skips**, Ruff clean over `python`, strict mypy clean
  over **179 package files**, and clean diff checks. No CI or workflow file was
  touched.

### M5b-114 — exact Python tree-to-pipeline style ownership (AVUI-REN-010, AVUI-RUN-030)

- `FramePipeline` now exposes the current StyleEngine association and an
  identity-conditional replacement operation. The operation validates both
  sides and applies the same theme-epoch invalidation/full-damage semantics as
  ordinary association changes.
- `WidgetTree` claims the association only when it actually replaces a
  different prior engine. Normal close and construction rollback clear that
  ownership first, restore the prior engine only while the installed engine is
  still current, and preserve any caller replacement made after construction.
- Tests cover empty and non-empty prior associations, caller replacement,
  normal restoration, constructor failure after installation, and a hostile
  real-then-failing restoration with original-error ordering. The full gate is
  green: **1525 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, strict mypy clean over **179 package files**, and clean
  diff checks. No CI or workflow file was touched.

### M5b-115 — exact Python session-to-pipeline sequence ownership (AVUI-REN-012, AVUI-RUN-030)

- `FramePipeline` now exposes its exact sequence-source callback and an
  identity-conditional replacement operation. `RuntimeSession` snapshots the
  pre-session source, retains the exact `Application.next_sequence` bound
  method it installs, and clears both ownership records before restoration.
- Normal close and constructor rollback restore the prior source only while the
  session's source is still current. A later caller replacement survives, a
  second session restores that replacement, and pipeline teardown no longer
  retains Application through a stale sequence callback.
- Tests cover exact installation, prior-source restoration, caller replacement,
  repeated sessions, four simultaneous real-then-failing cleanup seams, and a
  construction error ahead of nested hook/sequence cleanup faults. The full
  gate is green: **1526 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **179 package files**, and
  clean diff checks. No CI or workflow file was touched.

### M5b-116 — exact Python session-to-View damage ownership (AVUI-RUN-027, AVUI-RUN-030)

- `ViewRegistry` now exposes its exact full-damage sink and an identity-
  conditional replacement operation. `RuntimeSession` snapshots the prior
  sink and retains the exact `FramePipeline.invalidate_all` bound method it
  installs before any later setup can fail.
- Session close and constructor rollback clear both ownership records first and
  restore the prior sink only while the installed bound method is still
  current. A caller's later sink survives, repeated sessions restore the sink
  they displaced, and the registry cannot retain a stale pipeline callback.
- Runtime-session tests cover exact installation, prior restoration, caller
  replacement, repeated sessions, hostile real-then-failing damage restoration,
  sequence restoration in the same teardown, terminal idempotence, and clean
  construction unwind. The full gate is green: **1526 Python tests passed with
  18 expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI or workflow file was
  touched.

### M5b-117 — exact Python WidgetTree structural associations (AVUI-EVT-010, AVUI-LAY-010, AVUI-RUN-030)

- EventRouter now exposes its exact root tuple plus identity-conditional root
  replacement. FramePipeline likewise exposes its layout root/engine and can
  replace the pair only when both expected objects remain current.
- `WidgetTree` snapshots pre-tree Router/layout associations on first structural
  synchronization, conditionally advances its exact installations across
  mounts and unmounts, and recognizes the pipeline's own base-unmount clearing
  before selecting the next base. A caller replacement permanently relinquishes
  tree ownership; close restores prior values only while ownership remains.
- Tests cover multiple base roots, base removal, prior restoration, Router and
  layout caller replacements, two simultaneous real-then-failing close
  restorations, later root disposal, and terminal close. The full gate is green:
  **1527 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI or workflow file was touched.

### M5b-118 — terminal Python agent-view model observers (AVUI-AGT-013…014, AVUI-RUN-030)

- `AgentToolInspector` and `AgentDiffView` now snapshot and clear their model-
  observer IDs before removal during disposal. Both caller-owned and internally
  owned models lose the widget callback exactly once; repeated disposal cannot
  retry a failed external removal.
- Disposal still invokes the superclass hook in a `finally` path. WidgetTree's
  child-first disposal and scope cleanup therefore reach terminal `DISPOSED`
  even when a model performs the real removal and then raises, while the
  original model remains independently usable.
- Two tests cover clean caller-owned diff-model disposal and hostile tool-model
  removal, asserting empty observer registries, zeroed widget ownership, model
  reuse, terminal widget lifecycle, and aggregated shutdown failure. The full
  gate is green: **1529 Python tests passed with 18 expected platform skips**,
  Ruff clean over `python`, strict mypy clean over **179 package files**, and
  clean diff checks. No CI or workflow file was touched.

### M5b-119 — exhaustive Python agent-view unmount (AVUI-AGT-013…014, AVUI-RUN-030)

- `AgentToolInspector.on_unmount()` snapshots and clears its Scheduler,
  duration-timer, CommandRegistry, handler IDs, and action service before any
  callback. It then attempts timer cancellation, every handler removal, and the
  superclass hook independently before reporting the complete failure set.
- `AgentDiffView` applies the same terminal pattern to all command handlers and
  retained services. WidgetTree synchronous shutdown continues into disposal,
  scope teardown, and the model-observer cleanup from M5b-118 even when every
  removal performs real cleanup and then raises.
- Two hostile tests prove exact attempt order, empty parent handler ownership,
  released timer/service references, terminal widget lifecycle, detached model
  observers, and continued child-first shutdown. The full gate is green:
  **1531 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI or workflow file was touched.

### M5b-120 — exhaustive Python Table/TextView teardown (AVUI-WID-010…011, AVUI-RUN-030)

- `Table` and `TextView` snapshot and clear all CommandRegistry/Router handler
  IDs and retained services before removals. Each handler is attempted after
  hostile predecessors; TextView also resets pointer-selection state, while
  Table independently cancels both timers, resolves a pending sort command,
  invalidates active sort generations, and releases renderer/runtime services.
- Their disposal hooks now attempt runtime detachment, model/buffer finalizers,
  and superclass disposal independently. A failed unmount therefore cannot
  suppress the observer finalizer during the subsequent child-first disposal,
  and repeated detach cannot retry failed external ownership.
- The hostile AgentToolInspector integration covers its Table and TextView
  children with real-then-failing Command/Router removal, asserting empty
  registries, empty child ownership lists, released services, zeroed model/
  buffer subscriptions, and terminal parent/child shutdown. The full gate is
  green: **1531 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, strict mypy clean over **179 package files**, and clean
  diff checks. No CI or workflow file was touched.

### M5b-121 — exhaustive Python TextInput/TextArea teardown (AVUI-WID-007…008, AVUI-RUN-030)

- `TextInput` and `TextArea` now snapshot and clear their CommandRegistry,
  EventRouter, handler IDs, clipboard, validator, and pointer-selection state
  before external callbacks. Every command and Router removal is attempted,
  interaction state is reset independently, and one or many faults are
  reported only after the complete detach sequence.
- Their disposal hooks retry no cleared ownership. TextInput still invokes
  superclass disposal; TextArea independently attempts runtime detach, its
  buffer-observer finalizer, and superclass disposal, so a hostile unmount
  cannot strand a retained TextBuffer callback.
- Two tests inject real-then-failing removal for every command and Router
  handler, then prove empty registries/ownership, released services, zeroed
  TextArea buffer observation, terminal lifecycle, and continued WidgetTree
  shutdown. The full gate is green: **1533 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, strict mypy clean over **179
  package files**, and clean diff checks. No CI or workflow file was touched.

### M5b-122 — exhaustive Python ListView/TreeView teardown (AVUI-WID-009, AVUI-WID-022, AVUI-RUN-030)

- `ListView` now snapshots and clears its typeahead timer, Scheduler, item-
  renderer registry, CommandRegistry, EventRouter, and handler IDs before any
  external cleanup callback. Timer cancellation and every command/Router
  removal run independently, and typeahead state becomes terminal even when
  those callbacks fail.
- `TreeView` likewise clears Command/Router ownership before callbacks and
  attempts every registered handler removal. Both collection controls make
  disposal independently retry the now-empty runtime detach, invoke their
  model-observer finalizer, zero the subscription token, and call superclass
  disposal after hostile unmount.
- Two shutdown tests inject real-then-failing cancellation/removal callbacks
  and prove exact callback coverage, empty scheduler/handler registries,
  released service fields, detached injected-model observers, and terminal
  widget lifecycle. The full gate is green under a normal terminal
  environment: **1535 Python tests passed with 18 expected platform skips**;
  Ruff is clean over `python`, strict mypy is clean over **179 package files**,
  and diff checks pass. No CI or workflow file was touched.

### M5b-123 — exhaustive Python choice-surface teardown (AVUI-WID-010…012, AVUI-RUN-030)

- `_ChoicePopupPanel` now snapshots and clears its EventRouter and every handler
  ID before callbacks, attempts every removal, aggregates faults, and still
  reaches superclass disposal after a hostile unmount.
- `ChoiceSurface` now does the same for its typeahead timer, Scheduler,
  CommandRegistry, EventRouter, FocusManager, mounted WidgetTree, and handler
  IDs. Its unmount independently closes popup/opening state, clears argument
  entry, resets the open interaction, and detaches runtime services; disposal
  independently finalizes the model observer and invokes its superclass.
- A real open Menu test owns both trigger and popup handlers plus an active
  typeahead timer, injects real-then-failing argument/interaction, timer,
  command, and Router cleanup, and proves every callback ran exactly once,
  both widget layers were disposed, all services/registries were empty, and
  the injected model observer was detached. The full gate is green:
  **1536 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI or workflow file was touched.

### M5b-124 — exhaustive Python baseline form-control teardown (AVUI-WID-023, AVUI-RUN-030)

- Checkbox/Toggle (`BooleanControl`) now clear their CommandRegistry reference
  and local handler token before removal, so a failing registry callback cannot
  retain a mounted service graph or cause disposal to repeat the callback.
- `RadioGroup` now snapshots and clears its EventRouter, CommandRegistry,
  every Router handler, command handler, and pointer-option state before
  callbacks. It attempts every Router removal and the command removal
  independently, aggregates faults, and still invokes superclass disposal.
- One two-root shutdown test injects real-then-failing removal for both form-
  control command handlers and every radio Router handler. It proves exact
  cleanup order, continued shutdown from RadioGroup to Checkbox, empty
  registries and service fields, cleared pointer state, and terminal lifecycle
  for both roots. The full gate is green: **1537 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI/workflow file was touched.

### M5b-125 — exhaustive Python Button teardown (AVUI-WID-006, AVUI-RUN-030)

- `Button` now computes whether it owns mounted runtime state, then snapshots
  and clears its busy-warning Scheduler/timer, confirmation Scheduler/watchdog,
  pending confirmation generation/mailbox/deferred activation, Router and
  handler IDs, CommandRegistry handler and observer, active command/correlation,
  runtime busy state, queue, Scheduler, and confirmation service before any
  external callback.
- Warning cancellation, watchdog cancellation, modal-confirmation cancellation,
  every Router removal, command-handler removal, command-observer removal, and
  busy-interaction reset run independently and aggregate faults. Disposal sees
  terminal ownership and does not repeat those callbacks, while still invoking
  superclass disposal.
- A two-root test drives one Button into pending-command warning state and a
  second into pending-confirmation watchdog state, then makes every cleanup
  callback perform its real removal and fail. It proves exact one-shot order,
  empty timer/observer/owned-handler state, released confirmation mailbox and
  runtime services, continued sibling shutdown, and terminal lifecycle. The
  full gate is green: **1538 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package
  files**, and clean diff checks. No CI/workflow file was touched.

### M5b-126 — exhaustive Python Dialog teardown (AVUI-WID-013, AVUI-RUN-030)

- `_DialogActionWidget`, `_DialogPanel`, and `_DialogLayer` now snapshot and
  clear their CommandRegistry/EventRouter references and handler IDs before
  callbacks. The panel attempts every Router removal, every layer aggregates
  faults through disposal, and all invoke superclass disposal after hostile
  unmount.
- `Dialog` now clears every owner command handler plus Router, FocusManager,
  mounted WidgetTree, panel/body/action references, open/opening/auto-open/
  rebuild state, and invoker view/scope/trace context before removals. Terminal
  disposal also drops the close callback and invokes its superclass without
  repeating cleared handler callbacks.
- A real two-action open overlay test injects real-then-failing removal at the
  layer, panel, both action widgets, and owner, while a visual rebuild remains
  queued. It proves exact cross-layer callback order, empty registries and
  service fields, disposed lifecycle for retained layer/panel/action references,
  cleared close callback/context, continued queue drain without resurrection,
  and an empty tree. The full gate is green: **1539 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI/workflow file was touched.

### M5b-127 — exhaustive Python SplitPane teardown (AVUI-WID-020, AVUI-RUN-030)

- `SplitPane` now snapshots and clears its EventRouter, every input-handler ID,
  active divider, and drag origin before external cleanup. Pointer-capture
  release and all three Router removals run independently and aggregate faults;
  disposal sees terminal ownership and still invokes its superclass.
- A real arranged two-region SplitPane test begins a divider drag, preserves
  Router capture through tree notification so the widget fallback owns release,
  and injects real-then-failing release/removal callbacks. It proves exact
  release-before-handler order, empty capture/Router state, cleared drag/service
  fields, child-first terminal disposal, and an empty tree. The full gate is
  green: **1540 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, strict mypy clean over **179 package files**, and clean
  diff checks. No CI/workflow file was touched.

### M5b-128 — exhaustive Python status-surface teardown (AVUI-WID-024…025, AVUI-RUN-030)

- `StatusBar` now clears its CommandRegistry handlers plus ProviderManager,
  BindingEngine, and WidgetTree services before removals, attempts every handler,
  aggregates faults, and still invokes superclass disposal.
- `_NotificationCard` clears its EventRouter and action handler before removal.
  `NotificationCenter` snapshots every active expiry timer and clears each timer
  token, Scheduler, CommandRegistry/handlers, cards/layer/tree references, and
  rebuild/history state before attempting every cancellation and removal.
  Terminal disposal invokes superclass cleanup without repeating callbacks.
- A standalone StatusBar + NotificationCenter test posts two real timed
  notifications, mounts their actionable overlay cards, then injects real-then-
  failing cancellation/removal for both timers, both card routes, every center
  command, and the status command. It proves exact cross-root order, empty
  scheduler/command/Router registries, released service/overlay fields, zeroed
  active timer tokens, disposed cards/owners, and an empty tree. The full gate
  is green: **1541 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, strict mypy clean over **179 package files**, and clean
  diff checks. No CI/workflow file was touched.

### M5b-129 — terminal Python Label/ProgressBar timers (AVUI-WID-005, AVUI-WID-019, AVUI-RUN-030)

- `Label._cancel_marquee_timer()` and
  `ProgressBar._cancel_animation_timer()` now snapshot and clear their Scheduler
  plus timer token before calling cancellation. This applies consistently to
  property/lifecycle/reduced-motion transitions and ensures a real-then-failing
  cancellation cannot retain or later repeat runtime ownership.
- Both disposal hooks independently attempt the now-terminal timer detach and
  superclass disposal, aggregating faults if necessary.
- A two-root shutdown test arms a real marquee and indeterminate animation,
  injects real-then-failing Scheduler cancellation, and proves reverse-root
  callback order, empty Scheduler state, cleared timer/service fields, terminal
  lifecycle, and an empty tree. The full gate is green: **1542 Python tests
  passed with 18 expected platform skips**, Ruff clean over `python`, strict
  mypy clean over **179 package files**, and clean diff checks. No CI/workflow
  file was touched.

### M5b-130 — exhaustive Python agent-editor teardown (AVUI-AGT-004…008, AVUI-RUN-030)

- `AgentTranscript` now snapshots and clears every subclass command handler
  before removal, attempts all removals, and independently invokes TextView
  unmount cleanup. Disposal clears its model-observer token before the weak
  finalizer and still runs TextView buffer finalization and superclass disposal
  after any child-layer fault.
- `AgentComposer` now atomically clears both async timer tokens, completion and
  submission cancellation callbacks, pending IDs/draft, completed candidates,
  replaceable submission handler, composer command handlers, and all runtime
  registries/services before callbacks. It independently attempts both timer
  cancellations, both adapter callbacks, every composer handler, and inherited
  TextArea cleanup; disposal cannot repeat any external operation.
- Two hostile shutdown tests exercise the full subclass/parent stacks with
  real-then-failing timers, callbacks, CommandRegistry/EventRouter removals,
  and transcript model-observer removal. They prove exact attempt order, empty
  registries and timers, zero model/buffer subscriptions, terminal lifecycle,
  and inert late completion/submission results. The full gate is green:
  **1544 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI/workflow file was touched.

### M5b-131 — terminal Python AgentGraph ownership (AVUI-AGT-015, AVUI-RUN-030/035)

- WidgetTree now has an internal framework-owned retirement path that retains a
  structurally unmounted widget in its hook batch until asynchronous unmount and
  child-first disposal finish. `AgentGraph` uses it for task proxies removed by
  live model reconciliation, eliminating discarded ordinary-unmount ownership.
- `AgentGraph` snapshots and clears its duration timer, every command/Router
  handler, Scheduler/Focus/action services, detail focus/interaction state, and
  logical target maps before callbacks. It attempts every operation, detaches
  its model observer during unmount, invokes superclass hooks independently,
  and uses a weak finalizer for never-mounted/abandoned instances instead of
  relying on `__del__`.
- One hostile integration removes and fully disposes a live logical target,
  then makes the parent timer, all parent/child CommandRegistry/EventRouter
  removals, focus/interaction reset, graph-model observer, and child TreeModel
  observer perform real cleanup and fail. It proves exact one-shot order, empty
  registries/timers/maps, detached child TextView buffer observation, terminal
  parent/child/target lifecycle, and continued caller-model use. The full gate
  is green: **1545 Python tests passed with 18 expected platform skips**, Ruff
  clean over `python`, strict mypy clean over **179 package files**, and clean
  diff checks. No CI/workflow file was touched.

### M5b-132 — retained Python framework-surface retirement (AVUI-WID-003, AVUI-RUN-030/035)

- All fourteen internal direct-unmount call sites now transfer framework-owned
  widgets into WidgetTree's retained retirement batches. This covers Choice
  popup stale recovery/deferred/direct close; Dialog stale/error/deferred/direct
  visuals and confirmation hosts; and NotificationCenter layers, replacement
  cards, and history hosts. Public `WidgetTree.unmount()` remains caller-owned.
- Existing normal-close, saturated-close recovery, notification expiry/history,
  and real confirmation tests now retain the concrete old layer/panel/action/
  card/dialog objects and prove that queued work advances each to `DISPOSED`
  rather than merely removing its ID. Same-ID stale recovery also proves the
  replacement is distinct while the retired instance finishes safely.
- A new full-Internal-lane regression exercises a non-overlay framework child
  with no recovery Scheduler: rejected hook admission drops the unavailable
  unmount callback, immediately runs disposal, tears down the exact widget
  scope, and leaves the still-mounted owner valid for managed shutdown. The
  full gate is green: **1546 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package
  files**, and clean diff checks. No CI/workflow file was touched.

### M5b-133 — terminal Python widget callback release (AVUI-WID-024/034, AVUI-RUN-035)

- `CanvasWidget` now clears its injected renderer registry, resolved name/error,
  in-code paint and measure callbacks, and callback metadata during unmount and
  disposal. This preserves registered renderer ownership in the external
  registry while releasing runtime-only embedding callbacks exactly when the
  widget becomes terminal.
- `ChoiceSurface._detach_runtime_services()` now also clears the optional model-
  refresh callback used by CommandPalette projections. This runs for ordinary
  unmount and direct disposal and remains idempotent if a binding later closes.
- Two weak-reference regressions keep each widget object alive after managed
  shutdown and prove its external callback owner is nevertheless collectible.
  Existing Canvas self-clearing measure/paint and palette self-removing refresh
  tests remain green, proving the active callable is still snapshotted for the
  current delivery. The full gate is green: **1548 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI/workflow file was touched.

### M5b-134 — terminal Python operations-palette ownership (AVUI-AGT-023, AVUI-RUN-030/035)

- `OperationsPaletteCatalog` now owns its CommandRegistry observer through an
  exact weak finalizer. Close marks the catalog terminal, clears the observer
  token and all CommandRegistry/ProviderManager/WidgetTree references before
  the external removal, rejects later projection/population, and cannot repeat
  cleanup after a real-then-failing observer removal.
- `OperationsPaletteBinding` now installs weak refresh/filter callbacks and
  clears catalog, palette, context provider, and observer ownership before any
  detach callback. Filter-observer removal, pre-filtered reset, and refresh-
  callback reset are attempted independently and aggregated after cleanup.
  Refresh snapshots current collaborators so self-close during context lookup
  cannot invalidate the active call, while terminal state prevents stale
  callbacks and later explicit refresh.
- Binding construction now guards the initial pre-filtered mutation as well as
  callback installation and initial projection. Any failure rolls back every
  acquired palette mutation; when rollback also fails, the construction error
  remains first and every cleanup fault follows in exact attempt order.
- Seven focused tests cover successful and hostile construction cleanup,
  hostile catalog/binding detach, one-shot terminal state, post-close rejection,
  and weak-reference release of the service graph. The full gate is green:
  **1554 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI/workflow file was touched.

### M6a-8 — terminal Python worker-supervisor ownership (AVUI-RUN-017/023/030/035)

- `ViewWorkerSupervisor.close()` is now terminal and idempotent. It snapshots
  then clears its entry registry, frame observers, ViewRegistry, Scheduler,
  Clock, spawner, and reaping scope before invoking external cleanup, and
  rejects later worker operations with a typed closed-supervisor error.
- Every entry pre-clears its activity cleanup handle, heartbeat/handshake/
  restart/terminate/kill timers, transport, scopes, handshake/failure state,
  pending nonce/backoff, and View-model revision/synchronization maps. Activity
  detach, each timer cancellation, force-kill, transport close, and reaping-
  scope teardown run independently; underlying scope faults are flattened and
  the complete ordered error set is reported only after all attempts finish.
- Transport frame/decode/exit callbacks and every supervisor scheduler callback
  now hold only weak ownership. Stale callbacks see the cleared entry registry
  and do nothing; even a timer cancellation that fails before removing its
  pending callback cannot retain the closed supervisor or resurrect worker
  state when it later fires.
- Three focused regressions cover nine simultaneous real-then-failing cleanup
  paths, one-shot post-error close, stale transport delivery, pre-cleanup timer-
  cancellation failure, and weak-reference release of Application/spawner/
  observer/supervisor graphs. The full gate is green: **1557 Python tests
  passed with 18 expected platform skips**, Ruff clean over `python`, strict
  mypy clean over **179 package files**, and clean diff checks. No CI/workflow
  file was touched.

### M5b-135 — terminal Python widget-worker ownership (AVUI-WID-034, AVUI-RUN-030/031/035/040)

- `WidgetWorkerFacility` now owns accepted completion callbacks in its guarded
  task table instead of capturing them in worker, queued-delivery, or timeout
  closures. Completion, cancellation, saturation, failed admission, and failed
  timer registration each release the exact task callback; queued or timed work
  remaining after close can observe only weak terminal state and is inert.
- Close atomically marks the facility inactive, clears outstanding tasks,
  deadlines, callbacks, RuntimeQueue, Scheduler, and its executor reference,
  then attempts every deadline cancellation and executor shutdown independently.
  One failure is preserved directly, multiple failures form an ordered
  `BaseExceptionGroup`, and repeated close cannot retry external cleanup.
- Python completion deadlines now register with the optional supplied lifecycle
  scope, matching native behavior, so scope teardown removes the timer while
  cancellation still suppresses late completion delivery.
- Three hostile regressions cover simultaneous timer/executor cleanup failures,
  pre-cleanup timer-cancellation failure with later timer and queued delivery,
  weak-reference release of callback owners, and timer-registration rollback.
  The full gate is green: **1560 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package files**,
  and clean diff checks. No CI/workflow file was touched.

### M5b-136 — terminal Python selection-registry ownership (AVUI-TAG-016…018, AVUI-RUN-030)

- `SelectionManager.close()` now clears its Application, TagIndex, address
  resolver, selection maps, and claim-finalizer handle before releasing the
  sole-manager claim. Repeated close remains inert and every later registry
  operation still fails with the existing typed closed-registry diagnostic.
- The manager/selection ownership boundary remains intentional: selections
  cleared from the registry are released, while a caller-held `SelectionSet`
  continues to retain the exact index and resolver needed for live refresh or
  frozen dangling-state inspection after manager close.
- A weak-reference regression keeps the closed manager alive, proves the
  Application is immediately collectible, proves the held selection remains
  operational with its index/resolver owner, then proves those services become
  collectible when the final selection is released. The full gate is green:
  **1561 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI/workflow file was touched.

### M5b-137 — terminal Python managed composer editor (AVUI-AGT-008, AVUI-RUN-030)

- `ManagedComposerExternalEditor` now exposes explicit `closed` state and an
  idempotent `close()` that releases both its RuntimeSession and embedding
  callback. Post-close `edit()` raises the same clear terminal diagnostic as
  the callback-only adapter instead of retaining or using a stale session.
- `edit()` snapshots the active session/callback pair before suspension, so a
  callback may close or replace embedding ownership without invalidating the
  invocation already in progress.
- A weak-reference regression keeps the terminal adapter alive, proves its
  callback owner and a separately closed RuntimeSession are collectible, and
  covers repeated close plus post-close rejection. The full gate is green:
  **1562 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI/workflow file was touched.

### M6a-9 — terminal Python worker-process transports (AVUI-RUN-017/023/030/031)

- Both concrete View-worker transports now mark close terminal, reject further
  sending, and clear RuntimeQueue plus callback ownership before any native
  cleanup. A caller-held closed transport therefore cannot retain or deliver
  into its Application/supervisor graph, including while native cleanup fails.
- POSIX close independently attempts socket shutdown, process-group kill, all
  three thread joins, and socket close. Expected already-closed/not-connected
  socket outcomes stay benign; other faults are preserved in exact order.
- Windows close attempts Job termination first, closes the owned process early
  to unblock I/O if that termination fails, joins reader/writer/waiter
  independently, and otherwise closes handles after the joins. Normal
  operational termination remains best-effort and contained, while terminal
  close reports one failure directly or all failures as a `BaseExceptionGroup`.
- Portable hostile seam regressions inject six simultaneous POSIX cleanup
  faults and paired Windows Job/handle-close failures, then prove exact attempt
  order, one-shot state, inert post-close operations, and callback-owner release.
  The full gate is green: **1564 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package files**,
  and clean diff checks. No CI/workflow file was touched.

### M5b-138 — terminal Python provider-manager ownership (AVUI-DAT-001…009, AVUI-RUN-030/035)

- `ProviderManager.close()` now preserves only an immutable provider-ID
  diagnostic snapshot while releasing its live Application, EventEmitter,
  wall-clock callback, provider/scope registry, state observer, subscribers,
  pending samples/states, and recovery timers. `lookup()` no longer exposes a
  retained provider after close, and access to the released Application or
  installation of a new observer fails without reacquiring ownership.
- Close marks recursive entry while provider shutdown is running, pre-clears
  the complete live graph before residual timer cancellation, attempts cleanup
  after hostile provider stops, and remains terminal and idempotent after an
  error. State/sample delivery and resume paths recheck liveness after user
  callbacks, preventing a callback-triggered close from continuing fan-out or
  dereferencing the released Scheduler/entries.
- Three regressions cover callback-owner/Application/provider collection while
  the closed manager remains alive, recursively invoked close during state
  delivery, and sample fan-out termination when its first subscriber closes
  the manager. The full gate is green: **1567 Python tests passed with 18
  expected platform skips**, Ruff clean over `python`, strict mypy clean over
  **179 package files**, and clean diff checks. No CI/workflow file was touched.

### M5b-139 — terminal Python binding-engine ownership (AVUI-DAT-032…040, AVUI-RUN-030/035)

- `BindingEngine.close()` now snapshots bindings/scopes and its owned transform
  executor, then clears the Application, `BindingContext`, TransformRegistry,
  executor reference, error sink, and error boundary before any external
  unsubscribe, scope teardown, or executor shutdown. Existing hostile cleanup
  ordering and aggregation remain intact, while repeated close remains inert.
- A closed engine rejects validation, Application access, and installation of
  new error callbacks without reacquiring ownership; explicit callback clearing
  remains harmless. The default application-failure boundary safely becomes a
  no-op if an already snapshotted late delivery reaches it after terminal close.
  `RuntimeBindingGraph.close()` replaces its graph-owned widget endpoint
  registry before delegating to the engine, releasing declarative widget
  associations even when the graph object remains caller-held.
- Two regressions prove collection of Application/model/widget/transform/
  callback-owner state while the closed engine remains alive, cover every
  post-close API boundary, and prove the closed declarative graph releases its
  former endpoint registry. The full gate is green: **1569 Python tests passed
  with 18 expected platform skips**, Ruff clean over `python`, strict mypy clean
  over **179 package files**, and clean diff checks. No CI/workflow file was
  touched.

### M5b-140 — terminal Python model-registry ownership (AVUI-DAT-024/030/031, AVUI-RUN-030/035)

- `ModelRegistry.close()` now marks the registry terminal, snapshots immutable
  sorted model IDs for diagnostics, clears its live model map and RuntimeQueue/
  Scheduler references, and rejects later registration. Every formerly owned
  model pre-clears observers, pending/posted notification state, runtime queue,
  scheduler, and recovery-timer ownership before timer cancellation; late weak
  queue/timer callbacks therefore remain inert even when cancellation fails.
- `RuntimeModelGraph.close()` still detaches SelectionModel/ValidationModel host
  subscriptions in dependency-reverse order, then always closes the registry
  and aggregates a registry fault after earlier projection faults. Separately
  held models retain their value/projection APIs as detached objects, matching
  the existing post-graph-close contract, while the graph itself no longer
  retains them or their callback owners.
- Two new regressions prove Application/model/observer collection while the
  closed registry remains alive, post-close registration rejection, inert
  detached mutation, and exhaustive terminal cleanup when two recovery-timer
  cancellations both fail. The existing graph test now proves the registry is
  closed and lookup is empty while held projections preserve their documented
  values. The full gate is green: **1571 Python tests passed with 18 expected
  platform skips**, Ruff clean over `python`, strict mypy clean over **179
  package files**, and clean diff checks. No CI/workflow file was touched.

### M5b-141 — terminal Python command-graph ownership (AVUI-CMD-001…004, AVUI-RUN-030)

- `RuntimeCommandGraph.close()` now snapshots reverse keymap/alias cleanup
  order, clears the tracked handles and its entire `RuntimeCommandServices`
  reference before calling external registries, then preserves the established
  exhaustive removal and ordered exception aggregation. Reentrant or repeated
  close cannot retry a real-then-failing removal or reacquire collaborators.
- The active `services` property retains its typed public surface, while access
  after terminal close raises the existing structured construction diagnostic.
  Immutable command-order history remains inspectable and keymap ownership is
  visibly empty. A caller-held graph no longer retains CommandRegistry, Keymap,
  RuntimeWidgetForest, TypeRegistry, or the diagnostic callback owner.
- The existing hostile cleanup regression now proves service pre-clear; a new
  weak-reference regression covers the complete service bundle, repeated close,
  post-close rejection, and callback-owner release. The full gate is green:
  **1572 Python tests passed with 18 expected platform skips**, Ruff clean over
  `python`, strict mypy clean over **179 package files**, and clean diff checks.
  No CI/workflow file was touched.

### M5b-142 — terminal Python leaf-binding ownership (AVUI-DAT-032…040, AVUI-RUN-030/035)

- `Binding.detach()` now clears its callback lifetime lease and all live
  provider/model/widget subscription handles before releasing BindingContext,
  BindingServices (queue/clock/scope/scheduler/executor/error callbacks),
  resolved provider/model/widget adapters, registered transform chain, pending
  sample queue, and cached source/target values. It retains only immutable
  declaration/address/reference diagnostics plus counters and bounded errors;
  the retained queue object is empty while preserving lifetime counters.
- Direct low-level bindings previously relied on source subscriptions for
  lifetime when callers intentionally discarded the returned object. A
  clearable lease now preserves that behavior while active, but every callback
  observes `lease.binding = None` immediately on detach; scheduler/queue/worker
  callbacks use weak ownership. Failed unsubscribe/cancellation therefore
  cannot make a stale callback retain or revive the detached binding.
- A delivery-depth guard preserves the active collaborator snapshot when an
  error sink, transform, adapter, or other callback recursively detaches the
  binding; release occurs in the outermost delivery `finally`. Recursive
  cleanup itself is one-shot. New regressions prove full graph/callback-owner
  collection with the binding held alive, current-error projection after
  self-detach, inert later delivery, and recursive hostile-unsubscribe cleanup.
  The full gate is green: **1574 Python tests passed with 18 expected platform
  skips**, Ruff clean over `python`, strict mypy clean over **179 package files**,
  and clean diff checks. No CI/workflow file was touched.

### R1 — recovered-spec reconciliation and snapshot envelope (AVUI-SER-001/005/027)

- Restored and committed the complete specification files 10–16, adopted their
  integration revisions across files 00–09, and retained the stronger existing
  AVUI-DAT-036 window-binding contract. The full set contains 669 unique IDs in
  38 areas; files 00–14 define 631 without duplicates, and file 15 traces all
  of them plus its 38 locally defined acceptance/governance requirements.
- Added the byte-identical shared/package JSON Schema artifact
  `avui.snapshot/v1` and new public `avui.persistence` Python package. C++ and
  Python now construct, canonically serialize, decode, and validate the exact
  JSON-only snapshot envelope with versioned sections, bounded exact-JSON
  values, strict UTF-8, duplicate-key rejection, closed object shapes, app
  binding, and a configurable 16 MiB default ceiling.
- The top-level integrity object uses an internal dependency-free SHA-256
  implementation in C++ and `hashlib.sha256` in Python. Both commit to the
  compact sorted-key UTF-8 serialization excluding `integrity`, compare the
  digest before exposing any state, and reject tampering without partial
  results. The shared corpus proves byte-for-byte parity for Unicode, floats,
  null/boolean/container values, int64/uint64 boundaries, and digest output.
- The next persistence slice is AVUI-SER-002…004/006…013: complete the four
  sensitivity classes, declared-field capture by stable ID, migration chains,
  two-phase restore, stale-ID diagnostics, and atomic platform storage. The
  matrix now separates those gaps from the completed envelope rather than
  treating all persistence as one gated range.
- Full local gates are green after the change: **1415/1415 CTest**;
  **1588 Python tests passed with 18 expected platform skips** under an explicit
  interactive terminal profile; Ruff clean; strict mypy clean over **181
  package files**; Python bytecode compilation, schema-copy, JSON syntax, and
  diff checks clean. The one initial Python run inherited `TERM=dumb`, causing
  an existing CLI environment-sensitive test to take its intentional
  render-once branch; that exact test and the full suite passed with
  `TERM=xterm-256color`. No CI/workflow file was touched.

### R2 — four-class persistence sensitivity reconciliation (AVUI-SER-004, AVUI-WID-006)

- Replaced the pre-spec two-value widget sensitivity enum (`none`,
  `sensitive`) with the exact `public`, `internal`, `sensitive`, `secret`
  lattice in C++ and Python. Existing nonsensitive built-in declarations now
  explicitly use `public`; agent composer history/draft remain `sensitive`.
- Corrected the configuration-schema source generator, which had independently
  exposed `public`, `private`, `secret`. Both generated artifacts now expose
  the same four values as runtime inspection, and native embedded-schema
  generation consumes that corrected artifact.
- Focused verification is green: **15 native tests** across embedded schema and
  widget inspection, **46 Python tests** across schema drift, widget contract,
  and sensitive text input; Ruff and strict mypy are clean for the touched
  package. No CI/workflow file was touched.

### R3 — declared-only stable-ID persistence capture (AVUI-SER-002…004, AVUI-WID-006)

- Moved the language-neutral sensitivity/declaration values from the widget
  layer into `avui::core` / `avui.core`, retaining the existing widget imports
  as compatible aliases. Added matching public capture APIs under the C++ and
  Python persistence packages.
- Capture now projects only declared fields under stable object IDs, ignores
  undeclared runtime values and structural paths, applies declared defaults,
  rejects duplicate IDs/keys and wrong types, and accepts only bounded exact
  JSON. Public/internal values are retained; every sensitive value must pass a
  caller-supplied redactor and may be retained only in the redactor's safe
  result or excluded; any secret value reaching capture raises the stable
  `secret-value` hard failure.
- Reconciled concrete inconsistencies in the recovered docs and generated app
  schema: the obsolete example sensitivity `none` is now `public`, all example
  declarations explicitly carry `default` and `sensitivity`, and structural
  validation requires both. Nullable defaults and the documented `float`,
  `session-id`, `string-ring`, `layout-state`, and `column-widths` field types
  are accepted consistently by both capture implementations; unregistered
  domain types still fail closed until a type registry is wired.
- Full local gates are green: **1422/1422 CTest**; **1597 Python tests passed
  with 18 expected platform skips** under `TERM=xterm-256color`; Ruff clean;
  strict mypy clean over **183 package files**; Python bytecode compilation,
  generated-schema/copy checks, snapshot-schema parity, and diff checks clean.
  No CI/workflow file was touched.
- Remaining AVUI-SER-002/003 integration work is configuration/live-widget
  adaptation and selector-to-stable-ID resolution. The next dependency-ordered
  persistence slice is AVUI-SER-006…008: migration registry, migrated-section
  revalidation, two-phase restore values, and stale-ID diagnostics; durable
  storage AVUI-SER-009…013/027 follows.

### R4 — versioned snapshot section migrations (AVUI-SER-006)

- Added matching public `SectionMigrationRegistry` APIs in C++ and Python.
  Section schemas register an explicit minimum/current integer range and a
  current-schema validator; migrations register only adjacent steps keyed by
  their source version. Duplicate, unknown, non-adjacent, and out-of-range
  registrations fail immediately.
- Loading copies the source fields, applies every `vN → vN+1` step in order,
  validates the final value against the bounded exact-JSON snapshot domain and
  the registered current schema, and returns the current-version section only
  after all work succeeds. The source section and on-disk representation are
  never mutated.
- Unknown/too-old/too-new schemas or versions, missing steps, callback failure,
  invalid JSON, and current-schema rejection all return no section and one
  stable structured diagnostic. The newer-version diagnostic names the section,
  encountered version, and supported range as required by the recovered spec;
  no partially migrated fields are observable.
- Focused verification is green: **16 native persistence tests** and **26
  Python persistence tests**; Ruff and strict mypy are clean for the touched
  package. The immediately preceding capture commit passed the full **1422
  CTest / 1597 Python + 18 skipped** gate; the next full gate should include
  this additive migration slice. No CI/workflow file was touched.
- Next: AVUI-SER-007/008 two-phase restore planning and stale-ID/default
  handling, then durable storage AVUI-SER-009…013/027.

### R5 — two-phase restore planning and stale-ID policy (AVUI-SER-007/008)

- Added matching public restore-plan APIs in C++ and Python. Each stable object
  declares its fields once and assigns them to the builder or mounted phase;
  planning produces detached phase maps without mutating runtime state, making
  constructor seeding available before tree construction and mounted values
  separately available for the pre-first-frame application point.
- Restore reuses the exact capture value/type validator. Missing fields and
  objects receive declared defaults; malformed field/object values fall back
  deterministically with diagnostics; undeclared snapshot fields are ignored;
  secret-classified fields are never returned even if a hostile/legacy
  snapshot contains them. Duplicate declarations and invalid defaults fail as
  configuration defects rather than inventing state.
- Snapshot IDs absent from current declarations are ignored leniently and
  recorded in stable sorted order. `RestorePlan.inspect()` exposes the exact
  stale count/list and every structured diagnostic, including section, stable
  ID, and field, matching the recovered inspection contract.
- Full local gates are green for capture + migration + restore: **1429/1429
  CTest**; **1604 Python tests passed with 18 expected platform skips** under
  `TERM=xterm-256color`; Ruff clean; strict mypy clean over **185 package
  files**; Python bytecode compilation, generated-schema/copy checks,
  snapshot-schema parity, and diff checks clean. No CI/workflow file was
  touched.
- Remaining AVUI-SER-007/008 work is declarative-host integration: adapt
  config/live widget declarations, resolve capture selectors to stable IDs,
  apply the mounted map against the actual tree, and block the first
  interactive frame until that phase completes. Durable storage
  AVUI-SER-009…013/027 is otherwise ready to start independently.

### R6 — durable atomic snapshot storage (AVUI-SER-009…013/027)

- Added matching public C++ and Python snapshot-storage APIs. They resolve the
  exact XDG, macOS, and Windows default directories, treat an explicit override
  as the primary snapshot filename, derive `.bak` and lock paths, and reject
  unsafe bounded application/instance path segments. The generated declarative
  schema now closes and bounds `path`, `max_size_bytes` (16 MiB default, 1024
  byte floor), `write_interval` (5 s default, 1 s floor), and
  `multi_instance` (`disable` or `per-instance`); files 07, 13, and 16 agree.
- Writes create a private temporary in the target directory, flush/fsync it,
  sync the directory where supported, and atomically replace the destination.
  Only a validated existing primary may replace the last-known-good backup.
  Invalid primary/backup input degrades to structured diagnostics and no
  snapshot, never partial restore or startup failure. Oversize serialization
  returns before touching primary or backup.
- Each active store owns an advisory lock containing its instance ID. A
  contending instance either disables persistence or switches to an isolated
  `<app>.snapshot.<instance>.json` (and unique lock) according to policy. POSIX
  directories are forced to `0700` and snapshot/lock files to `0600`; the
  non-POSIX branch emits the required explicit permission-gap diagnostic.
- Matching monotonic trailing-edge coalescers retain only the latest pending
  snapshot, keep the first notification's deadline, and guarantee an explicit
  clean-exit flush. Fault-injection tests at the backup and primary replacement
  boundaries prove no partial file becomes visible and no temporary survives.
- Full local gates are green: **1437/1437 CTest**; **1610 Python tests passed
  with 18 expected platform skips** under `TERM=xterm-256color`; Ruff clean;
  strict mypy clean over **186 package files**; clang-format, Python bytecode
  compilation, generated-schema/copy checks, JSON syntax, strict MinGW syntax
  for the native Windows branch, and diff checks clean. No CI/workflow file was
  touched.
- Remaining persistence work is host integration, not another storage
  primitive: map validated config plus CLI `--state` into the store, adapt live
  declarations/selectors to stable objects, run migration and builder/mounted
  restore before the first interactive frame, schedule coalesced capture, flush
  on clean exit, and project resolved policy/capability diagnostics through
  inspection and `doctor`.

### R7 — restored-spec declaration and live-widget reconciliation (AVUI-SER-002…004/007…008, AVUI-WID-006)

- Reconciled the restored Schema 8.1 example with both implementations. The
  normative table field is now `columns` of domain type `column-widths` with
  default `auto`, replacing the implementation-only `column_widths`/generic
  object spelling. Files 07 and 13 now explicitly define dotted config keys as
  `<stable-id>.<field-key>` and longest planned stable-ID prefix resolution;
  snapshots retain the resolved stable ID and local key separately.
- Added matching C++/Python declarative resolvers that validate exact defaults,
  types, and four-class sensitivity, reject malformed/duplicate resolved keys,
  preserve dots inside widget IDs, retain non-widget application object IDs,
  and produce the exact `RestoreObject` input consumed by the existing
  two-phase planner. `column-widths` and `session-id` declarations are routed
  to the builder phase; other current domain types are mounted-phase state.
- The base Widget contract now captures/restores any declared same-named
  reactive property through its type-erased JSON adapter. Compound built-ins
  override that seam for table widths/order/sort/selection, list cursor and
  selection identity, tree expansion/selection, TextView/TextArea scroll
  anchors, SplitPane weights, and AgentComposer history/draft. State is applied
  through ordinary validated widget APIs where available, and stale model keys
  are ignored instead of fabricated.
- Full local verification is green: **1441/1441 CTest**; **1616 Python tests
  passed with 18 expected platform skips** under `TERM=xterm-256color`; Ruff
  clean; strict mypy clean over **187 package files**; Python bytecode
  compilation, generated-schema/copy, touched-file formatting, and diff checks
  clean. The repository-wide formatter command still reports unrelated
  pre-existing formatting drift, so this slice was kept to its established
  local style instead of reformatting surrounding code. No CI/workflow file
  was touched.
- Remaining work is now narrowly host-facing: load and migrate the selected
  snapshot before forest construction, supply builder values, apply mounted
  values after mount and before first frame, capture only configured fields,
  coalesce/flush writes, and wire config/CLI storage policy plus diagnostics.

### R8 — persistence policy reaches construction plans (AVUI-SER-002/009/027)

- Fixed the first host-integration blocker in both runtimes: stage-10
  construction plans now retain a detached copy of the fully validated
  top-level `persistence` section when one is declared. Plans without that
  section remain unchanged and persistence-inert.
- Focused verification is green: **20 native construction/resolver tests** and
  **24 Python construction/resolver tests**; Ruff, strict mypy for the changed
  package, and diff checks are clean. No CI/workflow file was touched.
- Next: initialize the store and migration/restore plan from this retained
  policy, seed builder fields before widget construction, then apply mounted
  fields before the first committed frame.

### R9 — live declarative-host snapshot restore (AVUI-SER-006…009, AVUI-WID-006/033)

- Both declarative hosts now resolve persistence enablement and validated
  storage policy before constructing the live graph. They open the matching
  durable store, retain storage/load diagnostics, load only a fully validated
  app-bound snapshot, migrate the `widgets` section in memory, and otherwise
  prepare declared defaults without making first-run or damaged state a startup
  failure.
- Builder-phase values are injected while the forest is being built: ordinary
  validated widget configuration is applied first, restored values override it,
  and the widget is attached to no parent or view root until that succeeds.
  Mounted-phase values resolve against the live forest after mount; the host
  drains lifecycle and restore work before focus and the runtime session's
  first-frame hook can render.
- Matching end-to-end tests write a real `avui.snapshot/v1` file, construct a
  table-backed declarative host, verify restored column widths before startup,
  and verify restored stable selection plus exactly one committed frame after
  startup. The same slice covers absent snapshots, unsupported newer widget
  sections, declaration defaults, explicit state paths, persistence
  enablement, size limits, and multi-instance policy plumbing.
- Reconciled `docs/progress_matrix.md` against the restored files 10–16:
  AVUI-CFG-032 is now correctly Done; AVUI-WID-006/033 describe the implemented
  snapshot and migration surfaces instead of the obsolete pre-code status;
  AVUI-SER-007/008 records live pre-first-frame host restore; AVUI-SER-009 now
  distinguishes host policy plumbing from the still-missing CLI flags and
  native source-relative path resolution.
- Focused verification is green: **60 native tests** across declarative
  persistence, widget construction, runtime hosts, codecs, capture, migration,
  restore, and storage; **69 matching Python tests**; Ruff and strict mypy are
  clean across the touched config/persistence packages. No CI/workflow file was
  touched.
- Next: capture the declared live fields in each host, apply the configured
  sensitive-value redactor, schedule trailing-edge writes using
  `persistence.write_interval`, guarantee the clean-exit flush, and then expose
  `--state`/`--no-persist` plus resolved policy/restore diagnostics through CLI,
  inspection, and doctor.

### R10 — live declarative-host snapshot capture and saving (AVUI-SER-002…004/027, AVUI-WID-006)

- Both declarative hosts now capture the configured persistence declarations
  from the live widget forest under their resolved stable IDs. A WidgetTree
  state-change notification is intentionally value-free: the host recaptures
  only declared fields, compares the redacted field map with its last baseline,
  and ignores unrelated invalidations that do not alter persisted state.
- Sensitive fields pass through an injected host redactor. The safe default
  excludes every sensitive value; `secret` values retain the capture layer's
  hard failure. End-to-end host tests declare table selection sensitive and
  verify that an injected redactor's sanitized value, rather than live content,
  is present in the written snapshot.
- Active stores own a monotonic trailing-edge save coalescer configured from
  `persistence.write_interval`. The host schedules its deadline through the
  ordinary runtime scheduler, reports storage diagnostics without failing the
  application, cancels the pending timer during ordered shutdown, captures the
  latest tree before unmount, and flushes that snapshot at the existing
  diagnostics/persistence shutdown step.
- Native virtual-time acceptance proves an existing snapshot remains unchanged
  at 4,999 ms, receives the latest state at 5,000 ms, and receives a newer
  unscheduled change during clean shutdown. Python acceptance proves a pending
  change is flushed by host close and decodes the resulting app-bound snapshot.
- Focused verification is green: **45 native declarative-host/WidgetTree/
  persistence tests** and **60 matching Python tests**; the modified redaction
  acceptance cases were rerun after their final assertions. Ruff and strict
  mypy are clean for the touched Python host/tree surfaces, the native build is
  green, and diff checks are clean. No CI/workflow file was touched.
- Next: add CLI `--state` and `--no-persist`, fix native source-relative
  `persistence.path` resolution, then expose resolved persistence policy and
  restore/storage diagnostics through inspection and `doctor`.

### R11 — persistence CLI, source paths, doctor, and live inspection (AVUI-SER-007…009/013, AVUI-CLI-007…009)

- Native and Python `run` now accept `--state PATH` and `--no-persist`.
  Explicit CLI state paths override declarative policy, while `--no-persist`
  disables loading and saving even when a state path is also supplied.
- Relative declarative `persistence.path` values resolve against the source
  document that supplied `/persistence/path`, including composed
  configurations, with the root configuration directory as the safe fallback.
  Native acceptance runs prove the source-relative path, explicit override,
  and disabled-persistence cases against real snapshot files.
- Both declarative hosts expose a value-free persistence inspection report:
  resolved enablement/path/policy, declaration and write accounting, the
  two-phase restore report including stale-ID count/list, and structured
  migration/storage diagnostics. `app.diagnostics_dump` carries the same
  report without exposing persisted field values.
- Both `doctor` implementations expose the snapshot schema, 16 MiB/1024-byte
  size policy, 5 s/1 s write policy, atomic replace/backup/advisory-lock
  guarantees, required POSIX `0700`/`0600` modes, and whether the current
  platform has an equivalent permission mechanism. The command remains
  read-only.
- Reconciliation against recovered file 13 closes AVUI-SER-007…009 in both
  runtimes. AVUI-SER-013 remains honestly partial only because its non-POSIX
  permission deviation must additionally appear in file 10's formal
  `avui.capability/v1` implementation profile; `doctor` itself now reports it.
- Verification is green: the complete native build, **45 native** focused
  configuration-host/persistence tests, and **96 Python** CLI, host, capture,
  migration, restore, snapshot, and storage tests. Ruff, strict mypy, and diff
  checks are clean. No CI/workflow file was touched.
- Next: implement the shared file-10 capability-profile producer as part of the
  protocol-neutral control-plane foundation, publish the remaining permission
  deviation there, and then proceed through the neutral operation/grant/
  consent/audit registry before any MCP or AHP adapter.

### R12 — formal implementation capability profile (AVUI-SER-013, Schema 11.3/17.3)

- Both runtimes now expose a strict typed `avui.capability/v1` implementation
  profile rather than an ad-hoc JSON object. The codec validates exact object
  shapes, bounded identity and deviation text, the complete closed 17-operation
  and 13-grant vocabularies from file 10, envelope versions and sizes, MCP/AHP
  versions/transports/build gates, session/subscription/timeout limits, unique
  declarations, and cross-field truthfulness constraints.
- `schemas/avui.capability.v1.schema.json` is the published Draft 2020-12
  artifact and its packaged Python copy is byte-identical. One shared
  valid/invalid corpus exercises the adapters-disabled build and the complete
  catalog profile in C++ and Python, including false-advertisement and malformed
  policy rejection.
- Current-build producers report implementation identity and real resource
  limits while declaring zero fully served catalog operations, zero enforceable
  control grants, and both MCP/AHP adapters absent. The internal dispatcher now
  serves app/view/widget introspection, but recovered file 10 requires an
  advertised operation to cover its complete declared target-class row; the
  profile therefore stays empty until that coverage is complete.
- On non-POSIX platforms both producers append the stable
  `PLATFORM-SER-013` deviation naming the missing `0600`/`0700` permission
  equivalent. AVUI-SER-013 is therefore complete rather than merely reported
  through storage diagnostics and `doctor`.
- Native and Python `doctor --format json` embed the profile; Python
  `inspect --format json` embeds it as well. The native runner still lacks the
  full stable `inspect` command and remains tracked under the broader CLI and
  control-plane rows rather than being hidden by this slice.
- Verification is green: the complete C++ build, **9 native** focused profile/
  doctor tests, and **41 Python** profile/schema/CLI tests. Ruff and strict
  mypy are clean for the changed Python production surface. No CI/workflow file
  was touched.
- Next: extend the neutral resolver across every `inspect`/`list` target class,
  then implement session/grant/consent/audit policy before either external
  adapter.

### R13 — control operation catalog and envelope codec (AVUI-CTL-015…017)

- Reconciled recovered file 10 Table 11.5 into one published
  `avui.control.operations/v1` artifact embedded by C++ and packaged
  byte-identically by Python. Typed immutable registries validate the complete
  17-operation order, target classes, S0–S3 effect levels, idempotency,
  operation-specific timeout defaults/bounds, cancellation modes, and result
  type names.
- Capability metadata preserves the table's actual selection rules instead of
  flattening them ambiguously: `get`/`watch` choose `tree.read` only for a
  semantic-tree target and `state.read` otherwise; `command.invoke` admits the
  documented `command.invoke`/`provider.exec` alternatives; ordinary rows
  require their one exact grant; inspect/list require none at envelope entry.
- Both public APIs now decode and encode strict bounded `avui.control/v1`
  envelopes. They reject oversize input before parsing, duplicate keys,
  malformed UTF-8/JSON, non-finite/out-of-domain JSON, excessive depth/nodes,
  missing or ill-typed required fields, unknown versions/operations, invalid
  addresses, operation/target-class mismatches, missing non-baseline tokens,
  and out-of-global-range timeouts. Valid input is value-owned, canonicalizes
  addresses, ignores additive unknown v1 fields, and clamps timeouts to each
  catalog row.
- `schemas/avui.control.v1.schema.json` and its packaged copy publish the
  envelope skeleton. One shared corpus drives both runtimes through valid,
  normalization, invalid, compatibility, authorization-baseline, and resource-
  bound cases. R14 adds a real dispatcher but keeps capability profiles empty
  until `inspect`/`list` cover their complete declared target-class rows.
- Verification is green: the complete native build and **1457/1457 CTest**;
  **1634 Python tests passed with 18 expected platform skips**. The focused
  control slice accounts for 13 native and 15 Python catalog/envelope/profile
  tests. Ruff is clean across the package and tests; strict mypy is clean over
  **191 package files**. No CI/workflow file was touched.
- Next: extend live resolution beyond app/view/widget to the remaining catalog
  target classes. Session-bound capability tokens, consent, audit/recording,
  mutation handlers, and adapters follow that neutral core.

### R14 — live introspection schemas and central-queue dispatch (AVUI-CTL-011/012/015)

- Published `avui.control.introspection/v1` as byte-identical source and Python
  package artifacts. It closes inspect arguments, list cursor/page-size
  arguments, `InspectionReport`, and `AddressPage` with explicit text/item/
  pagination bounds.
- Added matching live resolvers over Application, ViewRegistry, and WidgetTree.
  They accept only canonical in-application addresses, observe current liveness
  on the runtime writer, expose direct child addresses for app/view/widget
  inspection, and enumerate registered views or the selected View's mounted
  widget preorder without retaining runtime objects in results.
- Added matching neutral dispatchers. Validation happens before queue admission;
  accepted operations post one non-coalescible Internal-lane callback; deadlines
  and target liveness are checked at execution. Results are detached and
  bounded, pages are lexically deterministic, stale targets return
  `address.unresolvable`, saturation returns `false`, callback faults are
  contained/counted, and close cancels every pending request with its original
  request/trace correlation while queued callbacks become inert.
- Both declarative hosts own and expose the dispatcher and close it before the
  widget tree. This is an internal/library API only: MCP/AHP remain absent, no
  listener is opened, and mutation handlers are not installed.
- Reconciliation decision: the formal capability profile still advertises no
  operations. File 10 defines `inspect`/`list` over more target classes than the
  current app/view/widget resolver covers, so advertising either complete row
  would be premature. Provider/model/binding/command/tag/selection/snapshot/
  approval/diagnostic/semantic-tree resolution is the next slice.
- Focused C++ and Python tests cover schema validity, hierarchy, deterministic
  pagination, queue-only execution, execution-time expiry/timeout, pre-admission
  validation, saturation, callback containment, close cancellation, and live
  declarative-host wiring. Full verification is green at **1464/1464 CTest**
  and **1642 Python tests passed with 18 expected platform skips**; Ruff is
  clean across package/tests and strict mypy is clean over **193 package
  files**. No CI/workflow file was touched.

### R15 — live registry introspection and named-selection ownership (AVUI-CTL-011/015)

- The production resolver now reads the authoritative provider manager, model
  registry, binding engine, command registry (semantic commands plus
  declarative aliases), live tag index, and named-selection manager in addition
  to the existing application/View/widget graph. Inspection remains writer-only
  through the same central queue and returns identity/state summaries without
  provider/model payloads, command arguments, or other application data.
- Application inspection/listing now projects the union of live direct object
  addresses. Tag inspection/listing resolves current holders through the live
  widget tree; named live/frozen selections expose current member addresses.
  Inspection child projections cap at 10,000 while list sources retain the
  complete bounded registry so the dispatcher, rather than the resolver,
  rejects an oversized list instead of silently truncating it.
- `TagIndex` and `SelectionManager` gained deterministic read-only enumeration
  surfaces in both runtimes. Declarative hosts now own exactly one
  `SelectionManager`, expose it to library consumers, give it a mounted-widget
  address resolver, and close it after control dispatch but before the widget
  tree. This makes selection control objects real host state rather than test-
  only registry instances.
- Mirrored host tests inspect provider, model (native plan), binding, command,
  tag, and selection addresses, verify those objects appear below the
  application scope, and exercise paginated tag/selection membership listing.
  Full verification is green at **1464/1464 CTest** and **1642 Python tests
  passed with 18 expected platform skips**; Ruff is clean across package/tests
  and strict mypy is clean over **193 package files**. No CI/workflow file was
  touched.
- Capability truthfulness is unchanged: `inspect` still lacks session, overlay,
  snapshot, approval, diagnostic, and semantic-tree sources; `list` still lacks
  overlay and snapshot scopes. Neither operation is advertised until its whole
  Table 11.5 target row is served. MCP/AHP remain absent and no listener exists.
- Next: turn the host's real overlay, persistence snapshot, approval, and
  diagnostic lifecycles into stable addressable registries, then implement the
  semantic tree and control-session registry needed to finish the two read-only
  catalog rows.

### R16 — recovered-spec overlay, snapshot, and diagnostic reconciliation (AVUI-CTL-003/005/011/015)

- Rechecked the active control slice against the complete master set restored
  by `3936fca`, specifically file 02 Tables 3.9–3.10, file 10 Table 11.5, and
  file 13 snapshot retention. The earlier shortcut that left overlay widgets
  under a View address was incompatible with the recovered grammar and has
  been removed in both runtimes.
- Widget address scope is now assigned once at mount. A subtree mounted as an
  overlay root receives `app/overlay/{overlay}/widget/{id}` addresses; ordinary
  View widgets retain `app/view/{view}/widget/{id}` across same-run reparenting.
  This preserves the required identity of a View-owned dialog body while it is
  temporarily composed inside an overlay. Overlay-owned subtrees cannot escape
  the overlay lifetime that makes their addresses valid. Base-View and overlay
  roots have explicit deterministic projections, and the live resolver accepts
  widget chains under either legal scope.
- Overlay objects are live only while their root is mounted. App inspection
  exposes their direct addresses, View inspection/listing excludes overlay
  roots, and overlay inspection/listing returns only that composed subtree.
  Mirrored tests cover the exact overlay widget chains and the borrowed-widget
  address-stability case.
- Declarative hosts now expose their bounded append-only diagnostics as stable
  `diagnostic/dN` records. Inspect-only summaries reveal existence and record ID
  but never message content; later `get` remains responsible for `state.read`
  enforcement and redacted content.
- Added value-free retained-snapshot records (ID, creation time, section count).
  A successfully loaded snapshot is registered before runtime construction and
  every successful coalesced/clean-exit write refreshes the live catalog; failed,
  disabled, or oversize writes do not create addresses. The catalog is bounded
  to two records to mirror the storage layer's primary-plus-backup policy; it
  tracks the snapshot selected by load and successful writes made by this host,
  without separately decoding an unselected pre-existing backup. Snapshot
  inspect is metadata-only and immutable snapshot listing is empty.
- The neutral resolver now covers **12 of 15** addressable classes: application,
  View, overlay, widget, provider, model, binding, command, selection, tag,
  snapshot, and diagnostic. The remaining inspect sources are the real control
  session registry, approval registry/FSM, and semantic tree. Every target class
  named by the Table 11.5 `list` row now has a live source, but `list` is still
  incomplete until a real session grant set filters membership. Capability
  profiles therefore remain deliberately empty; MCP/AHP remain absent and no
  listener is opened.
- Full local verification is green at **1465/1465 CTest** and **1643 Python
  tests passed with 18 expected platform skips**. Ruff is clean across package
  and tests; strict mypy is clean over **193 package files**. No CI/workflow file
  was touched.
- Next: implement the serializable semantic tree, then the approval and session/
  token/grant core needed for grant-filtered listing and honest read-operation
  advertisement.

### R17 — serializable semantic/accessibility tree (AVUI-A11Y-003…005, AVUI-CTL-003/011)

- Added matching public `SemanticTree` projections in C++ and Python. Each
  projection derives its stable `avui://app/{app}/semantree/{view}` address
  from the selected View's widget scope and emits a deterministic versioned
  `avui.semantic/v1` JSON artifact without retaining or mutating widget state.
- Visible base roots are serialized before visible overlay roots. Every real
  widget node carries a stable widget address, role, accessible name, optional
  description, scalar value, optional numeric range, all nine required state
  flags (`enabled`, `focused`, `selected`, `checked`, `expanded`, `invalid`,
  `busy`, `modal`), labelled/described relationships, logical table
  coordinates/counts, and recursively composed children.
- Existing widget-specific accessibility inspection remains the authoritative
  state source. The projector normalizes Label's older top-level accessible
  name, ProgressBar's value/range detail, interaction/availability-derived
  states, and the virtualized `headers`, `rows`, `cells`, `options`, `items`,
  `children`, `blocks`, and `notifications` records used by Table, ListView,
  TreeView, transcript/status, and related surfaces. Virtual records receive
  deterministic artifact-local IDs and do not pretend to be addressable
  control objects.
- Modal overlay roots retain overlay-scoped widget addresses and expose their
  semantic modal state, so headless tests and future adapters can answer what
  is modal without reading painted glyphs. Hidden/collapsed subtrees are absent
  from the accessibility projection.
- The live control resolver now recognizes the semantic-tree object, reports a
  bounded node-count summary and addressable root widgets, and includes the
  selected semantic tree in application inspection/listing. Resolver coverage
  is now **13 of 15** addressable classes; only session and approval sources
  remain. Semantic content is deliberately not exposed by `get` yet: doing so
  before session/token enforcement would violate the recovered `tree.read`
  requirement rather than close it.
- Full verification is green at **1467/1467 CTest** and **1645 Python tests
  passed with 18 expected platform skips**. Ruff is clean across package/tests
  and strict mypy is clean over **194 package files**. No CI/workflow file was
  touched.
- Next: implement approval and control-session/token/grant registries, then use
  those grants for list membership and `tree.read`-guarded semantic `get` and
  `watch` before advertising any read operation.

### R18 — exact approval lifecycle and live control source (AVUI-AGT-009…012, AVUI-CTL-003/005/011)

- Added matching public C++ and Python approval records and bounded registries.
  They implement the recovered five-state FSM exactly: `REQUESTED` can become
  `PRESENTED`, `DECIDED`, `TIMED_OUT`, or `WITHDRAWN`; `PRESENTED` can become
  `DECIDED`, `TIMED_OUT`, or `WITHDRAWN`; terminal states are immutable.
- Requests value-own already-redacted JSON arguments and carry the capability,
  operation, canonical target, origin, risk, consequences, optional preview,
  data-leaving flag, trace ID, and bounded timeout. Defaults are fail-closed:
  60 seconds and deny. Policy allow plus remembered scope require an explicitly
  trusted registry, and remembered scope additionally requires its own trusted
  configuration switch.
- Each live or retained record has a stable
  `avui://app/{app}/approval/{id}` address. Pending work is capped at 64,
  retained records at 1,024, and request arguments at 64 KiB. Terminal overflow
  evicts the oldest terminal record only. Requester-scope teardown withdraws a
  pending request, registry close withdraws all remaining requests, and every
  transition cancels its timer and removes exact scope ownership once.
- Lifecycle publication uses the recovered event names
  `approval.requested`, `approval.presented`, `approval.decided`,
  `approval.timed_out`, and `approval.withdrawn` with the original trace ID.
  Both declarative hosts own and expose the registry, route its events through
  the ordinary application event path, and close it before tree teardown.
- The live control resolver now covers **14 of 15** addressable classes.
  Application children include approvals; approval inspection reports bounded
  lifecycle/risk metadata without exposing request arguments. Only the control
  session class remains absent. Capability profiles stay empty until a real
  session/token/grant set can filter membership and authorize complete catalog
  operations.
- Full verification is green at **1474/1474 CTest** and **1652 Python tests
  passed with 18 expected platform skips**. Ruff is clean across package/tests
  and strict mypy is green over **195 package files**. Focused approval,
  dispatcher, host, and event-taxonomy coverage accounts for 46 C++ and 36
  Python passing tests. No CI/workflow file was touched.
- Next: implement the control-session/token/grant registry, use it to filter
  list membership and guard semantic `get`/`watch`, then connect approval
  decisions to grant issuance, consent audit, and the `agent-approval` widget.

### R19 — control sessions, scoped grants, and honest read capability (AVUI-CTL-011/013/014/021)

- Added matching public C++ and Python control-session registries. Their exact
  six-state FSM is `CONNECTING`, `NEGOTIATING`, `ACTIVE`, `PAUSED`,
  `QUARANTINED`, and terminal `DISCONNECTED`; the eight recovered transition
  events carry session address/ID, adapter, complete client identity, reason,
  negotiated versions, current grants, trace ID, and a per-session monotonic
  sequence.
- Connect and negotiation each have a 10-second scheduler-owned deadline.
  Pause cancels cancellable work and suspends subscriptions; quarantine revokes
  the bearer token, cancels all work, and drops subscriptions; disconnect also
  releases transport, flushes audit hooks, and withdraws only approvals owned
  by that session. Cleanup hooks are exhaustive, failures are aggregated after
  state entry, terminal addresses expire immediately, and close is idempotent.
- Implemented the complete closed Table 11.11 vocabulary as thirteen separate
  `GrantId` values. R22 later reconciled the restored capability-class wording:
  each session can retain multiple independently revocable qualifiers per grant
  ID instead of replacing an earlier scope. Address qualifiers remain confined
  to the exposing Application, exact and terminal-wildcard matching are
  deterministic, and cross-application qualifiers fail construction.
- Activation issues an opaque, unique, session-bound token with a bounded
  expiry and grant snapshot; runtime authorization rechecks the current session
  state, exact token, expiry, current grant presence, and qualifier, so pause,
  quarantine, expiry, revocation, and disconnect take effect immediately. The
  default registry bound is the recovered profile's eight sessions.
- Both declarative hosts own and expose this registry, close it before the
  approval registry, and publish session events through the ordinary event
  path. The resolver now covers **15 of 15** addressable classes; session
  inspection exposes bounded identity/state/grant-count metadata and never the
  bearer token.
- `ControlDispatcher` now accepts the session authority and performs the
  external-session check on the central queue. The inspect/list baseline needs
  no bearer token, but every target and returned child/list address is filtered
  against the live session grants. App/View/Overlay identity plus the caller's
  own session remain baseline-visible; semantic, state, command, snapshot, and
  approval objects require their corresponding live grants. Internal consumers
  continue through the identical envelope/dispatcher path without an adapter.
- The machine-readable profiles now truthfully advertise `avui.control/v1`,
  exactly the complete `inspect` and `list` catalog rows, all thirteen grants
  the registry can enforce, and `maxSessions: 8`; MCP and AHP remain absent and
  no listener is opened. Full verification is green at **1483/1483 CTest** and
  **1661 Python tests passed with 18 expected platform skips**. Ruff is clean
  across the repository and strict mypy is green over **196 package files**.
  No CI/workflow file was touched.
- Next: implement `tree.read`-guarded semantic `get` and bounded `watch`, then
  connect approval decisions to grant issuance, consent audit, and the
  `agent-approval` widget before adding any external protocol adapter.

### R20 — complete grant-checked `get` operation (AVUI-CTL-011/015/017/021, AVUI-A11Y-004)

- Implemented the complete Table 11.5 `get` row in matching C++ and Python
  control resolvers and dispatchers. All nine admitted target classes now
  return a shared isolated `ObjectState` shape (`class`, `id`, canonical
  `address`, typed JSON-object `state`): widget, provider, model, binding,
  command, selection, approval, diagnostic, and semantic tree.
- The projections use the live writer-owned source for each class. Widget
  state reuses the existing inspection contract; provider state includes FSM,
  mode, flow/counters, and optional last-good value; model state includes kind,
  revision, delivery counters, and its exact value; binding state includes its
  declaration, delivery/queue counters, and bounded errors; selection and
  semantic state reuse their versioned serializable artifacts. Command aliases
  expose metadata but deliberately omit fixed argument values. Approval state
  includes only the registry's already-redacted owned arguments and lifecycle
  metadata; diagnostic content is reachable only through `get`, not baseline
  `inspect`.
- `get` admits only empty arguments and still runs solely through the central
  runtime queue. Adapter/session calls recheck ACTIVE state, the exact opaque
  bearer token, expiry, the current independently revocable grant, and the
  target qualifier at execution time. Semantic trees require `tree.read`; all
  other `get` classes require `state.read`. Invalid and expired tokens return
  bounded `capability.denied` results without echoing the bearer. The reserved
  trusted internal consumer uses the same envelope/dispatcher/object-state
  path.
- Extended the shared packaged `avui.control.introspection/v1` artifact with
  closed `GetArguments` and `ObjectState` definitions. Both implementation
  capability profiles now truthfully advertise exactly `inspect`, `list`, and
  `get`; `watch`, mutations, MCP, and AHP remain absent.
- Full verification is green at **1484/1484 CTest** and **1663 Python tests
  passed with 18 expected platform skips**. Ruff is clean across the repository,
  strict mypy is green over **196 package files**, the published/packaged schema
  copies match byte-for-byte, and `git diff --check` is clean. No CI/workflow
  file was touched.
- Next: implement the bounded `watch` subscription lifecycle across its full
  target-class row, including renew/cancel, per-session bounds, pause/resume,
  grant revocation, ordered sequence/diff/generation delivery, and
  backpressure, before advertising it.

### R21 — complete bounded `watch` lifecycle (AVUI-CTL-011/014/015/017/021, AVUI-A11Y-004)

- Implemented the complete Table 11.5 `watch` target row in matching C++ and
  Python control resolvers and dispatchers: view, widget, provider, model,
  selection, tag, and semantic tree. Each subscription begins with an isolated
  exact-JSON snapshot and then emits `ChangeEvent` records with a stable
  subscription ID, target, monotonic sequence and generation, event kind,
  full-root replacement diff, cumulative dropped-event count, and monotonic
  lease expiry.
- Kept the neutral surface deliberately small and aligned with the recovered
  catalog. Watch arguments are empty; the envelope's bounded timeout is the
  renewable lease (500 ms through 60 seconds), and the required
  `cancellationToken` is the stable subscribe/renew/cancel key. Reissuing the
  same session/target/key renews the existing subscription idempotently.
  `ControlDispatcher.cancel()` ends the stream through the central queue.
- Both implementations enforce exactly 64 active subscriptions per session,
  including the reserved internal consumer. A single writer-owned 50 ms
  scheduler pass exists only while subscriptions are live. It compares exact
  snapshots and never creates an idle repaint path. Pending state changes use
  a one-event latest-state mailbox: queue saturation cannot grow memory,
  replacement increments an explicit loss counter, and the next delivered
  full-root diff deterministically catches the consumer up. Mirrored
  saturation tests prove a visible sequence gap and the newest combined state.
- External streams recheck ACTIVE/PAUSED state, the exact opaque bearer,
  expiry, the current independently revocable `state.read` or `tree.read`
  grant, and its qualifier both when sampling and immediately before delivery.
  PAUSED sessions retain but suspend subscriptions; resume emits a complete
  `resumed` snapshot. Revocation between sampling and delivery terminates
  with bounded `capability.denied` instead of leaking the queued state.
  Lease expiry, explicit cancellation, disappearing targets, quarantine,
  disconnect, and dispatcher shutdown all converge on bounded stream teardown.
- Extended the shared packaged `avui.control.introspection/v1` artifact with
  closed `WatchArguments`, `WatchSnapshot`, and `ChangeEvent` definitions.
  Capability profiles now truthfully advertise exactly `inspect`, `list`,
  `get`, and `watch`, with `maxSubscriptionsPerSession: 64`; MCP, AHP,
  and mutations remain absent.
- Full verification is green at **1488/1488 CTest** and **1667 Python tests
  passed with 18 expected platform skips**. Ruff is clean across the repository,
  strict mypy is green over **196 package files**, and the native build plus
  focused host/profile/doctor/watch suites are green. No CI/workflow file was
  touched.
- Next: add the remaining guarded mutation handlers through the same
  dispatcher, then persist/revalidate/revoke remembered policy decisions before
  any MCP/AHP adapter.

### R22 — reconciled `approval.decide` and multi-scope grants (AVUI-CTL-017/021/022, AVUI-AGT-009…012)

- Reconciled recovered files 09 and 10 against the existing approval/session
  implementation. The five-state approval registry already matched Tables
  10.5–10.6, but Table 11.5's `approval.decide` row, capability-class
  delegation, decision-to-grant connection, and multiple scopes per grant ID
  were absent.
- Implemented matching central-queue `approval.decide` handlers in C++ and
  Python. Arguments are closed to `outcome` (`allow`/`deny`) plus the exact
  optional scope set (`once`/`session`/`scoped`/`remembered`); deny cannot carry
  a scope and allow defaults to once. Only a live retained approval in
  `PRESENTED` can receive a new operator decision. Terminal retries return the
  immutable first result (`outcome`, nullable scope, original approval trace
  ID) even when a retry proposes a conflicting verdict.
- External decisions recheck ACTIVE session state, the exact opaque bearer,
  expiry, current `approval.manage` grant, and its qualifier against the
  request's capability class on the writer queue. An external session cannot
  decide its own request and cannot approve delegation of `approval.manage`;
  this closes the recovered "never self-delegating" invariant. Approval
  visibility now uses the same capability-class qualifier rather than
  incorrectly comparing that qualifier with the approval address.
- Allowed `session` decisions issue a wildcard grant until disconnect;
  `scoped` decisions issue the request target as an exact qualifier; remembered
  decisions remain profile-gated and currently issue the live scoped grant;
  once decisions deliberately issue no reusable grant. Existing bearer tokens
  need no rotation because every authorization rechecks the session's current
  grant set. Parked-envelope continuation for once and durable remembered-grant
  persistence/reload remain explicit next work.
- Reconciled the grant store so one of the thirteen grant IDs can retain
  multiple exact or trailing-prefix qualifiers at once. Exact ID+qualifier
  duplicates remain rejected at activation, later grants are idempotent, live
  authorization succeeds when any current qualifier matches, and revocation
  can remove one qualifier or every qualifier for the ID. This prevents a new
  consent scope from silently erasing an earlier independent grant.
- Added and packaged the shared `avui.control.approval/v1` argument/result
  schema, passed approval ownership into both declarative hosts' dispatchers,
  and advertised exactly `inspect`, `list`, `get`, `watch`, and
  `approval.decide` as complete neutral operations. MCP/AHP remain absent and
  no CI/workflow file was touched.
- Verification: **1491/1491 CTest passed** and **1670 Python tests passed with
  18 expected platform skips**. Repository Ruff is clean and strict mypy is
  green over **196 source files**. Next: implement bounded Schema 11.2 audit
  and allow-once parked-envelope continuation, then the registered
  `agent-approval` widget before remaining mutations or adapters.

### R23 — bounded Schema 11.2 control and consent audit (AVUI-CTL-023, partial AVUI-OBS-018…020 / AVUI-SEC-016/021)

- Reconciled restored files 10, 13, and 14 against the live control stack.
  File 10 owns Schema 11.2 record semantics; file 13 separately requires
  durable Schema 14.2 append-only JSONL segments, record/segment digest chains,
  rotation, and platform-private storage; file 14 requires the same durable
  tamper evidence and a headless audit surface. This slice implements the live
  bounded Schema 11.2 producer/tail only and does **not** claim the durable
  storage clauses complete.
- Added byte-identical published and packaged `avui.audit/v1` JSON schemas and
  matching public C++/Python audit records/logs. Each retained record has a
  wall-clock RFC 3339 timestamp, per-session monotonic sequence, closed event
  name, mandatory trace/correlation shape, origin identity/adapter, optional
  operation/target/capability/approval references, structured outcome,
  redaction metadata, and a SHA-256 commitment to the exact pre-redaction JSON
  payload. The raw payload is transient and never retained by the audit record.
- The writer-owned tail defaults to the recovered 10,000-record / 32 MiB
  ceilings, supports smaller configured bounds, and writes an explicit
  `replay.marker` with `retention-evicted` whenever it retires older entries.
  Exact secret values and policy-classified fields are scrubbed before any
  record is retained; tests prove a bearer token appears only as the named
  `capabilityToken` redaction path and is absent from serialized records.
- Both declarative hosts now own and expose one audit log, close it after the
  dispatcher/session/approval producers, and preserve the same ordering during
  failed construction cleanup. Session registries emit all eight lifecycle
  transitions with negotiated client identity. Approval registries emit every
  requested/presented/decided/timed-out/withdrawn transition with origin,
  request trace, approval address, capability, risk, redacted arguments, and
  terminal decision metadata. Approval origins now carry the adapter and
  transport origin required by the recovered schema.
- The neutral dispatcher records accepted invocation and terminal result
  pairs, `tree.read`/`state.read`/`approval.manage` authorization outcomes, and
  watch subscription initial/renewal/terminal results. Watch polling does not
  create a successful capability record every 50 ms; a failed delivery-time
  recheck is always recorded before stream termination. Pending requests and
  live watches cancelled by dispatcher close receive terminal audit results.
- Reconciliation found two still-real audit gaps and the matrix names them
  explicitly: rejected pre-admission/backpressure requests are not yet in the
  audit trail, and the recovered rule places the initial capability decision
  before queue submission while the current writer-owned dispatcher performs
  its authoritative check at execution/delivery time. The next audit slice
  must resolve that concurrency boundary together with durable Schema 14.2
  storage rather than weakening the existing execution-time recheck.
- Also corrected stale native/Python doctor expectations so the truthful
  capability profile includes the already-complete `approval.decide` row.
  Verification is green at **1494/1494 CTest** and **1673 Python tests passed
  with 18 expected platform skips**. Repository Ruff is clean, strict mypy is
  green over **197 source files**, the shared schema copies match byte-for-byte,
  JSON/schema validation and native warning-clean builds pass, and no
  CI/workflow file was touched.
- Next: implement durable Schema 14.2 audit segments plus safe pre-admission
  request/capability recording, then parked-envelope allow-once continuation
  and the registered `agent-approval` widget before remaining mutations or
  MCP/AHP adapters.

### R24 — durable Schema 14.2 audit segments (AVUI-OBS-019 / AVUI-SEC-021 storage clauses)

- Reconciled file 13's Schema 14.2 example with its normative append-only JSONL
  prose. Both implementations write an immutable segment header with
  `closed_ms: null`, chained record lines, then an append-only `segmentClose`
  line carrying the close timestamp and digest. This preserves the required
  close metadata without rewriting an already-published header. Segment IDs
  use fixed-width monotonic filenames; a retained first segment may carry a
  non-null chain anchor after older sealed segments have been retired.
- Added matching public C++ and Python `AuditSegmentStore` APIs. Stores create
  the state directory's `audit/` child with POSIX `0700`, create segment/lock
  files as `0600`, acquire one non-blocking writer lock, append and fsync
  compact exact JSONL, and sync directory entries around creation/deletion.
  Record lines carry a global monotonic offset, the prior record digest, one
  exact Schema 11.2 record, and a digest over the other three fields. Sealed
  segments commit to every header/record byte and the next header carries that
  digest.
- Recovery rejects partial lines, duplicate JSON members, unknown shapes,
  application mismatch, broken offsets, broken record/segment links, invalid
  retained audit records, non-contiguous retained segment numbering, unsafe
  segment paths, and unmarked over-retention. It resumes an unsealed final
  segment safely or starts a fresh segment after a sealed tail. The live
  `AuditLog` accepts verified initial records and continues numeric record IDs
  plus per-session sequences rather than restarting them after a process
  restart.
- The live log now emits one atomic sink batch for an ordinary record plus its
  retention marker. It computes evictions without mutating the retained tail,
  invokes the durable sink first, and only then removes old live records, so a
  sink failure cannot cause a silent in-memory gap. The durable store rotates
  before a marker batch, persists and seals that batch, then retires only whole
  oldest sealed segments until both downward-configurable bounds hold. Crash
  recovery can finish a marker-recorded retirement that was interrupted after
  append but before deletion.
- Persistence-enabled declarative hosts own the durable store, seed the live
  log from it, expose payload-free `audit_inspection()` metadata, and close the
  log before sealing/releasing the store. Durable initialization failure is a
  bounded diagnostic with an in-memory fallback; hosts that did not opt into
  persistent state do not create filesystem artifacts. Standalone public store
  users receive explicit failures for tampering, lock contention, invalid
  configuration, or append failure.
- Verification is green at **1501/1501 CTest** and **1680 Python tests passed
  with 18 expected platform skips**. Ruff is clean across Python and strict
  mypy is green over **198 source files**. Native full builds are warning-clean,
  `git diff --check` is clean, and no CI/workflow file was touched.
- Remaining audit work: record syntactically valid requests and initial
  capability outcomes safely at pre-admission, including queue rejection and
  backpressure, while retaining the authoritative execution/delivery-time
  recheck. Then implement parked-envelope allow-once continuation and the
  registered `agent-approval` widget before remaining mutations or adapters.

### R25 — concurrent pre-admission authorization and backpressure audit (AVUI-CTL-021/023)

- Reconciled file 10's explicit ordering rule: dispatch arguments are fully
  validated first; every otherwise valid request then emits
  `operation.invoke`, and grant-bearing `get`, `watch`, and
  `approval.decide` requests emit their initial `capability.check` before any
  runtime-queue post. Invalid arguments still throw without consuming queue
  capacity or creating an audit record.
- Session and approval registries now publish immutable, mutex-protected
  admission snapshots whenever writer-owned state changes. External producer
  threads can therefore check active session identity, bearer expiry, current
  independently scoped grants, and retained approval capability class without
  reading the mutable writer-owned registries. Audit append/tail/count/close
  operations are serialized too, including durable sink calls, so concurrent
  producers retain one record-ID chain and one monotonic per-session sequence.
- A denied pre-admission decision completes synchronously without entering the
  queue and records invoke/check/result in order. An accepted request still
  performs the authoritative writer-time check; if authority expires or is
  revoked between admission and execution, a second denied capability record
  precedes the terminal result. Successful duplicate checks are suppressed,
  while watch delivery continues to audit any later loss of authority.
- A saturated internal lane still returns `false` and does not call the
  completion callback, preserving the public backpressure contract, but now
  records `operation.invoke` followed by an `operation.result` with
  `operation.cancelled`. Dispatcher-close races during admission also receive
  exactly one terminal result without locking recursively.
- Mirrored tests cover immediate denial with unchanged queue depth, admitted
  then expired authority, actual external-thread submission, concurrent audit
  producers, and queue rejection with no completion callback. Focused control
  verification passes **40/40 CTest registrations** and **40 Python tests**;
  the full suites pass **1503/1503 CTest registrations** and **1682 Python
  tests plus 18 platform skips**. Ruff is clean over owned Python/examples,
  strict mypy is green over **198 source files**, the native build is
  warning-clean, and no CI/workflow file was touched. The Python suite must run
  with a non-dumb test `TERM` because one CLI test intentionally exercises the
  interactive-host selection path; its first run under the shell's
  `TERM=dumb` selected the correctly degraded plain-text path instead.
- Next: implement the unified `consent-required` verdict with bounded parked-
  envelope continuation (especially allow-once), then register the
  `agent-approval` widget before remaining mutations or MCP/AHP adapters.

### R26 — unified consent policy and bounded parked continuations (AVUI-CTL-021…023, AVUI-AGT-009…012, partial AVUI-SEC-004/005/016)

- Reconciled the complete restored 17-chapter specification against the live
  control implementation. The inventory is stable at **669 unique canonical
  requirements in 38 areas**, with zero duplicate definitions and complete
  file-15 traceability for every requirement defined in files 00–14. The
  recovered consent contract exposed a real implementation gap rather than a
  document conflict.
- Added matching public C++ and Python capability-policy APIs with the exact
  `granted`, `denied`, and `consent-required` verdict vocabulary. Their safe
  default preserves the existing deny-by-default grant behavior. A custom
  resolver can request consent, but cannot promote inactive, invalid, or
  expired sessions, cannot grant without live scoped authority, and cannot
  bootstrap `approval.manage` through self-approval. Policy requests and
  decisions validate bounded exact-JSON arguments and bounded metadata.
- Integrated the policy point into the dispatcher's immutable pre-admission
  authorization path. Consent creates a redacted, correlated `ApprovalRequest`
  with origin identity, adapter, risk, consequences, preview/data-egress
  metadata, timeout, and requester session. The completion first receives the
  interim `consent.required` outcome and is then retained until one terminal
  approval outcome produces its final result.
- Added a single-owner terminal callback to the approval registry. It works
  whether installed before or after a terminal decision, runs exactly once
  after the lifecycle event is published, and does not lose the continuation
  if an event sink fails. The dispatcher caps parked work at the same hard
  **64-request** limit as pending approvals. Bound overflow fails closed.
- Allow-once now resumes exactly the original envelope with an ephemeral
  grant/resource override and does not mint reusable authority. Session and
  scoped decisions issue the normal live grant, then re-enter the ordinary
  execution authorization path. Approval waiting does not consume the
  operation's execution timeout. Deny, timeout, withdrawal, disappearing
  authority, dispatcher close, close/decision races, and continuation-queue
  rejection all finish the original request exactly once with correlated
  audit output and explicit counters.
- Mirrored tests cover policy redaction, allow-once non-reuse, repeat consent,
  denial, timeout, close races, exact audit order, terminal-callback timing,
  continuation backpressure, and the 64-request ceiling. Verification is
  green at **1508/1508 CTest registrations** and **1687 Python tests with 18
  expected platform skips**. Repository Ruff is clean, strict mypy is green
  over **199 source files**, the native build is warning-clean, and
  `git diff --check` is clean. No CI/workflow file was touched.
- Next: register the `agent-approval` widget and its keyboard flow, then route
  the remaining guarded mutation handlers through this same policy/approval
  continuation path before implementing MCP or AHP adapters.

### R27 — registry-backed agent approval overlay (AVUI-AGT-003/009…012, AVUI-CTL-022)

- Re-read the recovered files 09, 10, 14, and 16 as the authoritative approval
  contract. The `agent-repl` bundle remains a widget/profile composition and
  does not imply trust: remembered scope and non-deny timeout policy require a
  separate explicit trusted runtime stance. Canonical preview references are
  data locators only and never carry authority.
- Added the real `agent-approval` widget in C++ and Python and registered it in
  factories, declarative catalogs, profile generation, public Python exports,
  and configuration schemas. It derives from Dialog, remains inert until the
  host injects typed approval/preview services, takes one exclusive presenter
  lease, and drives the authoritative registry rather than maintaining a
  parallel decision state.
- Presentation is truthful and bounded: the modal shows textual risk,
  capability, operation, canonical target, consequences, complete origin,
  explicit data-egress state, redacted JSON arguments and exact argv, selected
  grant scope, visible monotonic countdown/default, and an independently
  resolved canonical preview. Unified diffs use the existing read-only
  virtualized `agent-diff-view`; unavailable, missing, malformed, and failing
  previews remain explicit. Inspection reports state/accessibility without raw
  request values.
- The presenter honors the restored queue rule: a request stays `REQUESTED`
  behind an existing topmost modal, then transitions to `PRESENTED` only when
  eligible. Queue advancement, Dialog focus trapping/restoration, terminal
  dismissal, timeout, requester withdrawal, and hostile observer failures are
  deterministic. Transition observers are isolated, the presenter lease is
  single-owner, and teardown exhausts timers, command/Router handlers,
  keybindings, observer ownership, and the lease.
- Registered semantic commands are enabled exactly while the selected record
  is `PRESENTED`. Enter allows, Esc denies, Ctrl+S cycles only the trust-admitted
  scopes, Ctrl+D toggles details, and bracket bindings navigate diff hunks.
  Dialog action-row buttons, pointer `widget.activate`, key bindings, and direct
  command invocation converge on the same handlers. Remembered issuance is
  trust-gated and the existing multi-scope grant registry supports independent
  revocation.
- Runtime hosts now retain one shared control-object resolver and attach a
  typed approval preview adapter to WidgetTree before lifecycle hooks drain.
  Embedders may inject a custom preview service. Approval trust and remembered
  admission are explicit host configuration flags and are never inferred from
  selecting `agent-repl`.
- Added mirrored approval widget/lifecycle tests, including headless rendered
  content, keyboard/pointer/action-row convergence, diff navigation, trust
  gating, exclusive presentation, topmost-modal deferral, virtual-time timeout,
  focus restoration, canonical preview references, and observer containment.
  `docs/progress_matrix.md` now marks AVUI-AGT-003 and AVUI-AGT-009…011 done;
  AVUI-AGT-012 remains partial only for declarative per-request-class timeout
  configuration and persisted/reloaded/revalidated remembered decisions with a
  public revocation/introspection route.
- Verification: warning-clean native build; **1515/1515 CTest registrations**;
  **1695 Python tests with 18 expected platform skips**; repository Ruff check;
  strict mypy over **200 package files**; generated profile-schema drift and
  package-copy checks; new approval-file Python/native formatting; clean
  diff checks. The repository-wide Ruff formatter still reports 153 pre-existing
  files outside this slice; they were deliberately not mass-reformatted. No CI
  or workflow file was touched.
- Next: implement the remaining guarded mutation handlers through the same
  three-verdict dispatcher, then complete remembered-policy persistence,
  trust revalidation, inspection/revocation, and bounded trusted timeout policy
  configuration before any MCP or AHP adapter.

### R28 — guarded validated `property.set` (AVUI-CTL-015/017/021/022)

- Reconciled the recovered Table 11.5 contract with the existing reactive
  property runtime instead of introducing a parallel mutation path. Both
  dispatchers now accept the exact `{property, value}` argument shape, reject
  malformed requests synchronously before audit/queue admission, and resolve
  only a still-live canonical widget target on the central writer queue.
- The production control-object resolvers invoke the widget's declared typed
  JSON conversion, normalization, equality, observer, and invalidation path.
  Successful results expose the normalized `appliedValue` and bounded
  `validationDiagnostics`; type/normalizer/observer rejection retains the old
  value and returns structured `validation.failed`; disappeared widgets return
  `address.unresolvable`.
- Capability selection for single and target-class catalog rows now derives
  from the shared operation catalog during admission. Alternative-grant rows
  fail closed until their handler supplies an explicit selector. External
  `property.set` requires a target-scoped `property.write` grant, rechecks it at
  execution, and uses the existing S2 three-verdict policy, redacted approval,
  bounded parking, and one-shot continuation path. Current capability profiles
  now truthfully advertise `property.set`.
- Mirrored tests cover pre-admission argument rejection, normalization,
  atomic invalid-value rejection, disappearing addresses, immediate ungranted
  denial, scoped grant success, revocation between admission and execution,
  consent parking, allow-once mutation, repeat consent, and denial without a
  second mutation. Verification is green at **1518/1518 CTest registrations**
  and **1698 Python tests with 18 expected platform skips**. The warning-clean
  native build, repository Ruff check, strict mypy over **200 package files**,
  generated config-schema drift check, capability-schema copy parity, focused
  native formatting check, and `git diff --check` all pass. No CI/workflow file
  was touched.
- Next: implement the eleven remaining Table 11.5 handlers, starting with the
  S1 focus/selection/scroll mutations whose runtime ownership seams already
  exist, then handle the more complex command/provider/export/snapshot/
  lifecycle operations. Remembered-policy persistence/revalidation and its
  public inspection/revocation route remain separate explicit work.

### R29 — guarded `focus.set` through the sole focus owner (AVUI-CTL-011/015/017/021)

- Added the complete empty-argument `focus.set` row to both dispatchers and
  truthful capability profiles. Widget targets resolve by canonical live
  address and selected-view targets choose the focus manager's deterministic
  first eligible traversal member; registered but inactive views are rejected
  explicitly rather than borrowing another View's widget tree.
- The runtime resolver calls the existing application focus manager—the only
  legal focus mutation path—so eligibility, modal trapping, cancellable
  `focus.request`, ordered events, derived focus state, and diagnostics remain
  authoritative. Success returns canonical `focusedAddress` and nullable
  `priorFocus`; missing targets return `address.unresolvable`, while absent
  scope/service, ineligible targets, inactive views, and vetoes return
  structured validation failure without focus drift.
- External calls use target-scoped `property.write` admission and repeat the
  authority check on the writer queue. Mirrored tests cover closed arguments,
  widget focus, selected-view focus, prior-focus reporting, inactive-view
  refusal, immediate ungranted denial, revocation between admission/execution,
  and successful scoped authority. The full repository gate passes: 1520/1520
  CTest registrations, 1700 Python tests with 18 expected skips, Ruff, strict
  mypy across 200 source files, config-schema drift, capability-schema parity,
  focused clang-format, and diff hygiene.
- Next: implement `scroll.to` after defining its cross-widget offset/anchor
  adapter from the recovered command vocabulary, then `selection.apply` once
  its named-set versus widget-range argument contract is made exact. The eight
  S2/S3 command/provider/export/snapshot/lifecycle rows and remembered-policy
  persistence remain explicit work.

### R30 — guarded `provider.refresh` through provider lifecycle ownership (AVUI-CTL-011/015/017/018/021)

- Reconciled recovered file 10's `provider.refresh` row with the already-live
  file 06 provider manager rather than creating a parallel acquisition path.
  Both dispatchers now require an empty argument object, resolve one canonical
  live provider target, and call `ProviderManager.request_refresh`, preserving
  its start/restart rules, manual-refresh eligibility, overlap coalescing, and
  provider-specific scheduling behavior.
- Added the shared `ProviderResult` shape: `runId` is the unique control
  envelope request ID, `status` is the closed `accepted|skipped|failed` refresh
  outcome, and `diagnostics` contains bounded provider-manager detail. This
  closes the recovered result contract without exposing provider payloads or
  private worker identifiers.
- External requests require target-scoped `provider.exec` at admission and
  repeat that check on the central writer queue. The catalog's existing S2
  policy routing remains authoritative for sensitive providers and allow-once
  continuations. Mirrored tests cover closed arguments, typed success, missing
  targets, immediate ungranted refusal, grant revocation between admission and
  execution, and successful scoped execution. The full repository gate passes:
  1522/1522 CTest registrations, 1702 Python tests with 18 expected skips,
  both 30-test dispatcher suites, the native build, Ruff, strict mypy across
  200 source files, config-schema drift, capability-schema parity, focused
  clang-format, and diff hygiene.
- Next: close `scroll.to` by adding one explicit cross-widget offset/anchor
  adapter, then `selection.apply`; do not advertise either until its recovered
  result contract and real mutation owner are both served. Eight S2/S3 rows and
  remembered-policy persistence remain explicit work.

### R31 — guarded cross-widget `scroll.to` (AVUI-CTL-011/015/017/021)

- Reconciled recovered Table 11.5's underspecified offset/anchor result with
  the existing scroll owners and recorded one closed cross-runtime contract:
  either an absolute `{row, column?}` offset or a stable anchor plus optional
  absolute column, never both. The result reports the applied clamped offset
  and current stable anchor. Missing anchors and non-scrollable targets fail
  without position drift.
- Added matching public adapters for all five core scroll surfaces. ScrollView
  uses cell offsets and no anchor; ListView, Table, and TreeView use their
  existing stable model keys; TextView uses retained `{lineId, wrapRow}`
  anchors and absolute line/column offsets. View targets select the first
  scrollable base-view widget in preorder and explicitly exclude overlays.
- Both dispatchers perform synchronous closed-shape/range validation before
  audit or queue admission, execute on the central writer queue, return the
  typed `ScrollResult`, require target-scoped `property.write` for external
  sessions, and repeat that authorization at execution. The operation is now
  truthfully advertised in both capability profiles.
- Mirrored tests cover conflicting arguments, base-view resolution with a
  scrollable overlay present, plain ScrollView clamping, absolute text offsets,
  stable list/table/tree and text anchors, unavailable-anchor atomicity,
  non-scrollable rejection,
  immediate ungranted denial, revocation between admission and execution, and
  successful scoped authority. The full gate passes **1524/1524 CTest
  registrations** and **1704 Python tests with 18 expected skips**; both
  dispatcher suites contain 32 tests. The native build, repository Ruff,
  strict mypy over **200 source files**, generated-schema drift, capability
  schema-copy parity, focused native formatting, and diff hygiene are green.
  No CI/workflow file was touched.
- Next: implement `selection.apply` against the existing widget and named-set
  selection owners. The eight remaining handlers are `command.invoke`,
  `selection.apply`, `input.inject`, `binding.update`, `model.export`,
  `snapshot.capture`, `snapshot.restore`, and `lifecycle.control`; remembered
  policy persistence/revalidation remains separate work.

### R32 — guarded cross-widget `selection.apply` (AVUI-CTL-011/015/017/021)

- Reconciled recovered Table 11.5 with the existing widget and file-08 named-
  selection owners. The recovered catalog fixed the target classes, S1 level,
  `property.write` grant, and `SelectionResult`, but did not define a complete
  cross-widget wire representation. File 10 now records one exact replacement
  contract: stable JSON keys for list/tree, row or row/column keys for table,
  grapheme offsets for TextInput, and retained line-ID/grapheme locations for
  TextArea/TextView. Requests are bounded to 4,096 ranges; empty clears.
- Added atomic public replacement adapters to ListView, Table, TreeView, and
  TextView in both runtimes, while TextInput and TextArea reuse their existing
  grapheme-safe cursor/selection owners after complete prevalidation. Every
  key, column, retained line, and grapheme boundary is validated before a
  widget mutates, and normalized results are deterministic.
- Widget targets resolve exactly. View targets choose the first selectable
  base-view widget in preorder and never an overlay. Named live/frozen sets
  apply in member order with per-member isolation: dangling, disabled,
  incompatible, or invalid members do not count, successful peers remain
  applied, and a non-empty request accepted by no member fails. Empty requests
  clear every compatible member and may validly return a zero count.
- Both dispatchers now reject non-exact argument shapes before audit or queue
  admission, execute only on the central writer, return exact
  `{ranges, memberCount}`, require target-scoped `property.write` externally,
  and repeat authorization at execution. `selection.apply` is now truthfully
  advertised by both current-build capability profiles.
- Mirrored control tests exercise all six widget families, normalized output,
  invalid-request atomicity, base-view preorder with a selectable overlay,
  heterogeneous named-set isolation and clearing, immediate ungranted denial,
  grant revocation between admission and execution, and successful scoped
  execution. The work also fixed a latent native test lifetime bug: the
  externally owned fixture property is now released before its widget subtree
  is deliberately destroyed. The full gate passes **1527/1527 CTest
  registrations** and **1707 Python tests with 18 expected skips**; both
  dispatcher suites contain 35 tests. The warning-clean native build,
  repository Ruff check, strict mypy over **200 package files**, generated
  config-schema drift check, capability-schema copy parity, and diff hygiene
  are green. No CI/workflow file was touched.
- Next: implement `command.invoke` against the existing typed command router.
  The seven remaining handlers are `command.invoke`, `input.inject`,
  `binding.update`, `model.export`, `snapshot.capture`, `snapshot.restore`, and
  `lifecycle.control`; remembered policy persistence/revalidation remains
  separate work.

### R33 — guarded typed `command.invoke` (AVUI-CTL-011/015/017/018/021/022)

- Reconciled the restored files 07, 10, 13, and 16 around one explicit command-
  exposure contract. Commands and outer public aliases default to `local` and
  cannot be invoked externally; `safe` exposure requires `command.invoke`
  scoped to the public command ID, while `provider` exposure requires a named
  live provider and `provider.exec` scoped to its canonical address. Alias
  exposure is never inherited. Declarative aliases now accept the exact
  `agent` block, and the shared generated schema publishes and validates it.
- Both command registries expose value-owned, synchronized admission snapshots
  that resolve aliases/fixed arguments, validate the final typed schema, and
  redact sensitive fields before audit or approval display. Execution repeats
  exposure, schema, and provider-liveness checks on the runtime writer and then
  invokes the existing command router with the envelope trace, selected View,
  focus scope, and focused widget. Registry terminal observers finish pending
  control envelopes exactly once without creating a parallel command system.
- Both dispatchers now implement the complete terminal command lifecycle:
  immediate and pending results, exact bounded `CommandResult`, cooperative
  cancellation, deadlines, close cancellation, and per-session bounded
  idempotency joining plus terminal-result caching/conflict rejection. S3
  consent routing is fail-closed; provider arguments shown in approval and
  audit records use the command schema's sensitive-field projection, while the
  pre-redaction payload digest remains authoritative. Admission and execution
  both recheck scoped authority. Capability profiles now advertise the row.
- Mirrored tests cover typed success, local-exposure rejection, declarative
  safe/provider exposure, alias/schema redaction, pending completion,
  duplicate in-flight joining, cached retries, conflicting retry keys,
  explicit cancellation, timeout, dispatcher-close terminal audit, provider
  consent, allow-once execution, and exposure withdrawal before continuation.
  The full local gate passes **1531/1531 CTest registrations** and **1712
  Python tests with 18 expected platform skips**. The warning-clean native
  build, repository Ruff check, strict mypy over **200 package files**, shared
  generated-schema drift/copy checks, formatting, and diff hygiene are green.
  No CI/workflow file was touched.
- Next: implement `input.inject`, then `binding.update`; the six remaining
  Table 11.5 handlers are `input.inject`, `binding.update`, `model.export`,
  `snapshot.capture`, `snapshot.restore`, and `lifecycle.control`. Remembered-
  policy persistence/revalidation and its public inspection/revocation route
  remain separate work before MCP/AHP adapters.

### R34 — guarded routed `input.inject` (AVUI-CTL-011/015/017/021/022)

- Reconciled restored file 10's Table 11.5 row with the runtime event model and
  recorded the previously missing exact wire contract. `input.inject` accepts
  only `{"events": [...]}` with 1–256 closed `InputProjection` objects across
  the seven supported key, text, paste, mouse-button, mouse-motion, and wheel
  event types. Payloads and modifiers are normalized before execution; trace,
  sequence, timestamp, source, and target remain runtime-owned.
- Both runtimes resolve View targets against the current selected View and
  widget targets exactly. They preflight the whole batch against focus,
  hit-testing, predicted pointer capture, mount, effective visibility, and
  enablement before emitting any event, so a scope escape or stale target
  rejects atomically. Accepted input enters the ordinary event router with the
  envelope trace and the application emitter `control:input`; no second input
  path was introduced. The exact result is `{eventsDelivered, target}`.
- Both dispatchers perform synchronous closed-shape validation, require S3
  target-scoped `input.inject` authority for external sessions at admission and
  again on the central writer, and use the existing consent/allow-once
  continuation. All non-null injected text is redacted from consent and audit
  projections while the pre-redaction payload digest remains authoritative.
  Capability profiles now advertise the row, and successful execution appends
  the dedicated `input.inject` audit event plus the ordinary operation result.
- Mirrored tests route all seven event families, verify normalization and trace
  propagation, reject malformed grapheme payloads before queueing, prove mixed
  keyboard/pointer scope failures are atomic, and cover consent redaction,
  focus drift before approval, allow-once execution, and exact widget scope.
  The full pre-guard repository gate passed **1533/1533 CTest registrations**
  and **1714 Python tests with 18 expected platform skips**. After the final
  target-eligibility guard, the warning-clean native rebuild, both focused
  native tests, all 40 Python dispatcher tests, repository Ruff, strict mypy
  over **200 package files**, schema drift/copy checks, formatting, and diff
  hygiene are green. No CI/workflow file was touched.
- Next: implement `binding.update`. The five remaining Table 11.5 handlers are
  `binding.update`, `model.export`, `snapshot.capture`, `snapshot.restore`, and
  `lifecycle.control`; remembered-policy persistence/revalidation and its
  inspection/revocation route remain separate work before MCP/AHP adapters.

### R35 — guarded live `binding.update` (AVUI-CTL-011/015/017/021)

- Reconciled restored Table 11.5's previously incomplete `BindingResult`
  description with files 06 and 07. `binding.update` accepts exactly `{}` and
  forces one re-evaluation of the exact live binding; it does not rewrite its
  declaration or graph topology, which remains the validated configuration-
  reload path. Forward/two-way bindings read the current provider last-good,
  model-path, or widget-property value, while one-way-to-source bindings use
  the existing reverse write-back owner.
- Added matching binding-local monotonic re-evaluation revisions and the
  closed `queued|applied|no-source-value|backpressured|disabled|failed`
  outcome set. Forward values enter the ordinary bounded binding queue and
  retain its update mode, transforms, validation, backpressure, managed-worker
  placement, recovery, and declared error policy. `queued` deliberately does
  not claim that a later binding-lane or worker turn has completed. Provider
  bindings never manufacture a value when no last-good sample exists.
- Both resolvers require the exact canonical binding address and return exact
  `{revision, outcome}` results. Both `get` projections now expose the current
  control re-evaluation revision and last outcome. Dispatchers reject non-empty
  arguments synchronously, require exact-target `property.write` for external
  sessions at admission, route through the shared S2 policy path, and repeat
  authorization on the central writer before touching the binding. Current
  capability profiles now truthfully advertise the operation.
- Mirrored control tests cover forward queued delivery on the subsequent
  binding-lane turn, reverse synchronous application, disabled bindings,
  provider-without-sample behavior, revision/state projection, malformed and
  missing targets, immediate ungranted refusal, authority revocation between
  admission and execution, and successful exact-scope execution. The full
  gate passes **1535/1535 CTest registrations** and **1716 Python tests with 18
  expected platform skips**. The warning-clean native build, repository Ruff,
  strict mypy over **200 package files**, generated config-schema drift and
  schema-copy parity, focused formatting, and diff hygiene are green. No
  CI/workflow file was touched.
- Next: implement `model.export`. The four remaining Table 11.5 handlers are
  `model.export`, `snapshot.capture`, `snapshot.restore`, and
  `lifecycle.control`; remembered-policy persistence/revalidation and its
  inspection/revocation route remain separate work before MCP/AHP adapters.

### R36 — safe worker-backed `model.export` and restored-spec reconciliation (AVUI-CTL-011/015/017/018/021/022; AVUI-SER-014…018/028)

- Reconciled restored files 10, 13, 14, and 16 with one exact control wire
  contract: `format`, explicit destination, explicit `export-what-I-see` or
  `export-all` scope, explicit force flag, and an optional presentation. A
  model's visible scope requires one exact canonical Table/ListView/TreeView
  presentation so multiple widgets can never be resolved implicitly;
  semantic-tree and named-selection projections accept either explicit scope
  without a presentation. The exact result reports format, byte size, row
  count, and excluded/redacted totals.
- Added matching public export services in both runtimes. All six required
  formats stream redacted rows on a bounded worker without constructing a
  second full redacted dataset. CSV uses CRLF/RFC-4180 quoting and both CSV/TSV
  prefix formula-like cells after optional leading whitespace. Same-directory
  private temporary files are flushed and atomically committed; no-clobber is
  the default, force replacement is explicit, and cooperative cancellation
  removes incomplete temporary output. Sensitive-key subtrees are excluded and
  injected exact secret values are masked before serialization.
- Runtime resolvers snapshot full table/list/stream/tree/generic models or the
  selected live visible index/column projection, plus semantic-tree and named-
  selection projections. TreeView now exposes its current visible stable-key
  order in both languages. Dispatchers add guarded S3 execution with target-
  scoped `data.export` admission and writer-time rechecks, consent/allow-once
  continuation, deadlines, cancellation, close cleanup, active/terminal
  counters, and a dedicated correlated `data.export` event. Capability
  profiles now truthfully advertise the handler.
- Reconciled the restored audit prose with the already-published Schema 11.2:
  the `data.export` event payload supplies destination, format, scope, and row
  count to the audit pipeline, while the retained `avui.audit/v1` record stores
  the invoking identity and `payloadDigest`, not a new raw payload field. The
  progress matrix splits completed export requirements AVUI-SER-014…018/028
  from still-unimplemented staged session persistence AVUI-SER-019…020. It
  also keeps AVUI-WID-021 Partial because the older widget-local palette
  handlers still return in-memory projections instead of routing destination
  requests through the shared service.
- The full local gate passes **1538/1538 CTest registrations** and **1723
  Python tests with 18 expected platform skips**. The warning-clean native
  build, repository Ruff, strict mypy over **201 package files**, generated
  config-schema drift, capability-schema copy parity, focused native
  formatting, and diff hygiene are green. No CI/workflow file was touched.
- Next: implement `snapshot.capture` and `snapshot.restore` against the
  existing snapshot/persistence owners, then `lifecycle.control`. These are
  the three remaining Table 11.5 handlers. Separately, close AVUI-WID-021 by
  routing the local palette export command through this service rather than
  returning only an in-memory projection.

### R37 — scoped snapshot capture and live restore (AVUI-CTL-011/015/017/018/021/022; AVUI-SER-001…013/027)

- Reconciled the restored files 10, 13, and 16 with the implementation. The
  persistence chapter's mandatory two-phase, pre-first-frame timing now
  explicitly governs automatic startup restore. The control-plane
  `snapshot.restore` row is separately specified as an intentional live S3
  lifecycle transaction, so the two valid restore paths no longer contradict
  each other. Capture accepts exactly `{}`; restore accepts exactly one same-
  application canonical snapshot address and requires the snapshot's retained
  application/View scope to match the envelope target exactly.
- Added matching public snapshot control services. Capture snapshots declared
  stable-ID persistence state on the central writer, then uses the existing
  bounded atomic `SnapshotStore` from a managed worker. Restore resolves one
  of the host's two retained immutable snapshot records, worker-validates its
  encoded envelope, and posts the already-validated state back to the writer.
  Snapshot-store access is synchronized in both languages so control commits
  cannot race the ordinary coalesced persistence writer.
- Both runtime hosts expose canonical application, selected-View, and retained
  snapshot objects through the live resolver. Application capture covers all
  instantiated declared persistence state; View capture filters that state to
  the selected mounted View. Live restore merges builder and mounted values,
  captures prior field values, applies through the existing restore owner,
  rolls back attempted fields on failure, and advances one bounded monotonic
  generation only after success. Re-saving the restored baseline is best
  effort and cannot invalidate an otherwise successful live transaction.
- Both dispatchers now validate, schedule, cancel, time out, close, count, and
  audit `snapshot.capture` and `snapshot.restore`. External capture requires
  exact-target `data.export` at admission and writer execution. External
  restore requires exact-target `lifecycle.control`, follows the shared S3
  consent path, and supports non-reusable allow-once continuation. Capability
  profiles, doctor/inspect expectations, and the progress matrix advertise
  only the now-live operations.
- Mirrored service tests prove queued capture cancellation occurs before any
  primary-file write. Mirrored host integration tests cover application and
  selected-View capture/restore, exact-scope rejection without state drift,
  restore generations, external grants, S3 consent/allow-once continuation,
  and dedicated audit events. The full local gate passes **1540/1540 CTest
  registrations** and **1725 Python tests with 18 expected platform skips**.
  The warning-clean native build, repository Ruff check, strict mypy over
  **202 package files**, generated config-schema drift, capability-schema copy
  parity, focused native formatting, and diff hygiene are green. No CI/workflow
  file was touched.
- Next: implement the last Table 11.5 operation, guarded
  `lifecycle.control`. Then route the local operations-palette export command
  through the shared export service (AVUI-WID-021) and implement remembered
  policy persistence/revalidation before adding MCP/AHP adapters.

### R38 — guarded lifecycle control and restored-spec reconciliation (AVUI-CTL-011/015/017/018/021/022)

- Reconciled restored file 10's vague pause/stop/restart wording with the
  lifecycle owners in files 03 and 10. The closed request is
  `{"action": string, "reason"?: string}` and the exact result is
  `{"action": string, "from": UPPERCASE_STATE, "to": UPPERCASE_STATE}`.
  Applications and Views accept `stop`; sessions accept `pause`, `resume`,
  `quarantine`, and `stop` (disconnect). Success requires a real transition.
  Open-ended application pause/resume was not invented because
  `RUNNING ⇄ SUSPENDED` is the paired managed-external-activity contract;
  application restart remains process-supervisor-owned and isolated View
  restart remains worker-supervisor-owned.
- Both runtime resolvers delegate to the existing FSM owners. Application stop
  runs the complete ordered shutdown. A selected/sole mounted View stop runs
  its containing application's ordered shutdown; a non-selected View uses the
  View registry's termination path. Session transitions use the session
  registry and retain its audit/events/cleanup behavior. External sessions are
  denied lifecycle control over themselves so teardown cannot erase the
  requester's audit identity mid-operation.
- Both dispatchers perform synchronous target-specific action validation,
  require exact-target `lifecycle.control` authority for external sessions at
  admission and again on the central writer, and route S3 requests through the
  existing consent/allow-once continuation. Successful execution emits the
  dedicated correlated `lifecycle.control` audit event. The current capability
  profile now truthfully advertises all 17 neutral Table 11.5 operations.
- Mirrored tests cover application ordered shutdown, selected and non-selected
  View termination, all four session actions, malformed and unsupported
  actions, S3 consent/allow-once continuation, self-session denial, exact
  target scope, writer-time grant revocation, and successful execution after
  regrant. The full local gate passes **1543/1543 CTest registrations** and
  **1728 Python tests with 18 expected platform skips**. The warning-clean
  native build, repository Ruff check, strict mypy over **202 package files**,
  generated config-schema drift/schema-copy parity, touched native formatting,
  and diff hygiene are green. No CI/workflow file was touched.
- Next: close AVUI-WID-021 by routing local operations-palette export through
  the shared service, then persist/reload/trust-revalidate/inspect/revoke
  remembered policy decisions. After that, reconcile public package/target
  topology and add the stable C ABI/bindings before MCP/AHP adapters.

### R39 — shared-service widget export and restored-spec reconciliation (AVUI-WID-021; AVUI-SER-014…018/028; AVUI-OBS-018)

- Reconciled restored files 05, 10, and 13 around the two valid invocation
  shapes. A widget-targeted local `model.export` command accepts exactly
  `{format, destination, scope, force?}` because its target already is the live
  presentation. A control-plane request targeting a model retains file 10's
  optional `presentation` field and requires it for `export-what-I-see`.
  Table, ListView, TextArea, and TextView all register the same closed local
  schema, so mount order can no longer alter the global command contract.
- Added one matching shared widget export controller per runtime. It snapshots
  exact JSON data on the writer, delegates all file work to the existing
  bounded ExportService, and completes the pending CommandRegistry operation
  only on the runtime writer. Table's visible scope preserves the active
  filtered/sorted index and visible column order; its all scope preserves full
  model order and columns. ListView has the analogous projection; both text
  surfaces export their current content. Every declarative host injects the
  same ExportService and AuditLog into its WidgetTree and control resolver;
  standalone trees own safe bounded defaults.
- Local exports now produce real CSV/TSV/JSON/JSONL/Markdown/text files with
  the service's redaction, formula sanitization, RFC-4180, atomic no-clobber,
  explicit-force, cancellation, and temporary-file cleanup guarantees. Every
  terminal path appends a reserved-internal-identity `data.export` operator
  record carrying the request/result payload into the digesting audit layer.
  Existing destinations remain unchanged without force, while explicit force
  replaces them atomically.
- Completion is loss-aware. The controller retains the worker terminal value
  and owns a widget-scope 50 ms scheduler recovery. If the ordinary lane-2
  completion is rejected or accepted and later evicted by provider saturation,
  the next writer timer completes it exactly once. Widget unmount, Python
  WidgetTree close, and host shutdown synchronously detach first, cancel active
  service operations and recovery timers, fail pending commands, audit the
  cancellation, and leave neither destination nor temporary output. Python
  tree close now runs unmount hooks synchronously before closing tree-owned
  export/audit services rather than dropping queued hooks.
- Mirrored tests cover visible/full ordering, selected columns, text output,
  audit identity/status, no-clobber, force replacement, worker-side pending
  completion, provider-message eviction recovery, active unmount cancellation,
  service ordering, and temporary-file cleanup. The full local gate passes
  **1545/1545 CTest registrations** and **1721 Python tests with 27 expected
  platform/interpreter skips**. The complete warning-clean native build,
  repository Ruff check, strict mypy over **203 package files**, generated
  config-schema drift, schema-copy parity, touched native formatting, and diff
  hygiene are green. No CI/workflow file was touched.
- Next: persist, reload, trust-revalidate, inspect, and revoke remembered
  policy decisions, including trusted declarative per-request-class approval
  timeout defaults. Then reconcile native target/package and Python public
  package topology before implementing the stable C ABI and bindings.

### R40 — persisted, revalidated, revocable remembered approvals (COMPLETE AVUI-AGT-012; AVUI-AGT-018…020 / AVUI-SER-019…020 PARTIAL)

- Reconciled restored files 09, 10, 13, 14, and 16 around one bounded policy
  model. `settings.approvals` is a closed declarative block with an explicit
  trusted-only `remembered` switch, a 24-hour default TTL bounded from one
  minute to 365 days, and closed timeout rules for `default` plus every one of
  the 17 Table 11.5 request classes. Every timeout is bounded from 1 to 300
  seconds; omission preserves the 60-second deny default. `on_timeout: allow`
  and remembered decisions are rejected outside trusted posture, and remembered
  policy additionally requires persistence.
- Added matching bounded, thread-safe remembered-policy registries. A decision
  retains only its stable ID, exact capability, scoped authority, operation,
  canonical target pattern, exact or explicitly prefixed redacted argument
  pattern, creation/expiry, and required trusted posture. Active retention is
  capped at 256. Secret reveal and approval-management authority are prohibited
  from persistence. Inspection contains no unredacted request data; revoke and
  clear are public, deterministic operations.
- Remembered approval no longer masquerades as an ordinary session grant.
  Consent creates the durable policy record, the policy engine returns its
  exact ID, and the dispatcher verifies that same record immediately before
  queued execution. Revocation, expiry, disabled remembered policy, lost trust,
  or a changed request therefore denies the parked operation without mutation.
  Session and scoped approval choices retain the existing live-grant behavior;
  once remains one-shot.
- Both declarative hosts carry effective CLI/config trust into the approval
  runtime, compile timeout rules, and merge remembered decisions into version 3
  of the `avui.session/v1` snapshot section without discarding other fields.
  Restore accepts only valid, unexpired, enabled, trusted records and emits a
  diagnostic for stale/invalid input. A persisted record is reloadable and
  immediately revocable through the host's public approval registry. The rest
  of agent-session exact resume remains correctly Partial.
- Mirrored unit and integration tests cover exact/prefix matching, bounds,
  expiry, trust and feature disablement, malformed restore, prohibited
  capabilities, schema closure/bounds, security validation, per-operation
  timeout selection, persistence/reload/revocation, preservation of unrelated
  agent-session fields, policy inspection, and revocation between consent and
  writer execution. The complete local gate passes **1554/1554 CTest
  registrations** and **1740 Python tests with 18 expected platform skips**.
  The warning-clean native build, repository Ruff check, strict mypy over
  **204 package files**, generated config-schema drift, focused native
  formatting, and diff hygiene are green. No CI/workflow file was touched.
- Next: reconcile native target/installed-package topology and Python public
  package topology, then implement the stable C ABI and language bindings.

### R41 — installable native component topology (AVUI-CPP-002…014/020…030 PARTIAL)

- Split declarative configuration out of the native semantic core into a real
  `avui_config` library. `avui_core` now has no YAML/config or terminal
  dependency; `avui_terminal` is a separately removable concrete backend
  target; `avui_cli` is a separately removable executable target whose installed
  program remains `avui-run`. Rendering remains deliberately merged into core,
  as file 11 permits, with an explicit interface component recording the
  boundary. Existing lower-case build-tree aliases remain compatible.
- Added installed CMake targets `AVUI::core`, `AVUI::render`, `AVUI::config`,
  `AVUI::terminal`, and `AVUI::cli`, package configuration/version files, and
  per-component pkg-config metadata. Dependency discovery is component-aware:
  core-only consumers do not load YAML or Curses, while config/terminal/CLI
  consumers receive the dependencies their selected component requires.
- Added explicit static/shared selection and install gates. A genuine
  core-only build with config, CLI, terminal, and tests disabled compiles and
  installs only core/render libraries, headers, targets, and pkg-config files;
  config headers are absent. The normal full build continues to produce the
  runner, declarative host, terminal backend, and all tests.
- Added a package-level CTest that installs the current build into an isolated
  prefix, configures and builds an external C++17 consumer through
  `find_package(AVUI COMPONENTS core render config)`, runs it, and checks the
  installed pkg-config components. The warning-clean full build and all
  **1555/1555 CTest registrations** pass; the focused installed-package test
  and the independent core-only configure/build/install proof also pass. No
  CI/workflow file was touched.
- Next: reconcile the recovered appendix catalogs and worked configurations
  against the generated schemas and both runtimes, then complete Python public
  package topology. Native symbol visibility, sanitizer presets,
  vcpkg/Conan metadata, the C ABI/host targets, and bindings remain explicit
  later gaps.

### R42 — restored-spec example and catalog reconciliation (AVUI-CFG-006 / AVUI-CLI-013 COMPLETE; AVUI-EVT-001…013 / AVUI-CMD-001…004 PARTIAL)

- Audited every canonical owner row in restored files 10–16 against the existing
  matrix. The master set contains **658** unique canonical requirements, not
  669: files 00–09 own 342, files 10–15 add 316, and file 16 republishes
  artifacts without allocating IDs. The draft intentionally leaves
  `AVUI-MAINT-004…015` unused. `docs/progress_matrix.md` now records the exact
  inventory and no longer hides restored-catalog gaps behind broad Done rows.
- Reconciled all four Appendix 17.3 worked configurations in both YAML and
  JSON. Timer/channel providers now declare required freshness policies; the
  file provider uses the owned `mode`/`interval`/`stale_after` keys; the kiosk
  uses canonical `keyed-list` and `list-view` registered names. A new executable
  spec-example test extracts all eight fenced documents, runs the shared parse,
  structure, registry, reference, and semantic validators, and proves each
  YAML/JSON pair is model-identical.
- Replaced the under-specified shared control-endpoint schema with distinct MCP
  and AHP shapes. MCP owns `stdio`, `streamable-http`, and `websocket`; AHP owns
  `ipc`, `message-port`, and `websocket` plus bounded unique non-empty channels.
  Both generated schema copies and both structural-validator suites cover valid
  and cross-protocol-invalid declarations.
- Corrected Appendix 17.13 to republish the four TreeView events already owned
  by file 05. A registry diff found the remaining event-conformance work:
  approval/session events and `focus.scope.pushed`/`restored` are absent from
  the shared corpus, obsolete `focus.scope.entered` remains, and
  `runtime.queue.overflow` is neither accepted nor emitted. Table 4.7 requires
  that emission to name lifecycle lane 0 and the collapsed intent, so
  AVUI-RUN-033…040 and AVUI-EVT-001…013 are correctly Partial until implemented.
- Diffed Appendix 17.14 against both runtime command catalogs. Both lack the
  same nine published IDs: `list.cursor_next`, `list.cursor_prev`,
  `list.cursor_home`, `list.cursor_end`, `overlay.dismiss`, `session.new`,
  `view.next`, `view.previous`, and `view.scroll_to`. Existing generalized
  commands do not substitute for canonical IDs; AVUI-CMD-001…004 and dependent
  widget/session rows are now correctly Partial rather than receiving
  registry-only placeholders.
- Verification: **12 focused Python tests pass**, including all eight restored
  worked examples; generated-schema drift and focused Ruff checks pass. The
  warning-clean native build passes, as do the new native schema test and the
  installed-package consumer test. Diff hygiene is clean. No CI/workflow file
  was touched.
- Next: reconcile the shared event corpus and implement the lifecycle queue
  overflow diagnostic without calling user code under the queue mutex. Then
  implement the canonical command IDs with real handlers, followed by Python
  package topology and the remaining native visibility/package-manager/C ABI
  work.

### R43 — lifecycle overflow diagnostics and exact shared event catalog (COMPLETE AVUI-RUN-033…040 / AVUI-EVT-001…013)

- Closed the Table 4.7 lifecycle-overflow observability gap in both queues.
  Any posting thread records the collapsed lifecycle intent and increments the
  existing counter without blocking. Repeated collapses are aggregated by
  intent in a fixed 64-record side buffer; a hostile stream of distinct intent
  strings folds into one bounded aggregate while preserving the total count.
  The queue wakes its owner, but invokes no observer from the posting worker.
- Overflow observers run only from `drain()`, after the queue mutex is released.
  Mirrored tests reenter `counters()` from the observer to prove the no-lock-
  across-callback invariant. Observer delivery uses a stable snapshot, and
  explicit registration IDs let hosts detach only their own callback.
- Both declarative hosts translate each writer-side record into a retained
  human diagnostic and a normalized direct `runtime.queue.overflow` event.
  The payload is `{lane: 0, collapsed_intent, collapsed_count}`, shares the
  Application sequence/monotonic clock domain, and travels through the same
  Router journal and ChannelHub as other runtime diagnostics. Host teardown
  removes the queue observer before releasing the event graph.
- Reconciled Appendix 17.13 and `tests/events/event_conformance.json` exactly:
  all **78 framework event types** now match, plus the corpus's permitted
  `user.application.refresh` example. Added approval/session events,
  `focus.scope.pushed`, `focus.scope.restored`, and queue overflow; removed the
  obsolete `focus.scope.entered`. Both runtime taxonomies accept the resulting
  shared corpus.
- Verification: **49 focused Python runtime/event/host tests** pass; focused
  Ruff and strict mypy checks pass. The warning-clean native build succeeds,
  and the two shared event-corpus tests plus mirrored queue and declarative-host
  overflow tests pass. Diff hygiene is clean. No CI/workflow file was touched.
- Next: implement the nine published command IDs with real handlers rather than
  registry-only aliases: list navigation first, then overlay dismissal,
  scroll-to, view switching, and the session-new persistence boundary. After
  that, complete Python public package topology.
