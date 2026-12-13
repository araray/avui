## 17. Appendices

**Document control:** version `1.0.0-draft.1`; status: draft; master file `16-appendices.md` of the 17-file Markdown master set; applies to files 00 through 16.

This chapter collects the specification's normative artifacts into one reference surface: the lifecycle and consent state machines, the language-neutral event and command references, the default keymap, worked configuration documents, reference schema skeletons, protocol schemas and message examples, the C++ and Python API sketches, the consolidated glossary, and the release/security/parity checklists. Per the appendix rule of [file 00, §1.1.4], this chapter introduces no new normative content: every artifact is republished from — and remains owned by — the chapter cited with it, and every requirement identifier that appears is a cross-reference to a row owned by files 00–15, not an allocation. Where an owning chapter and this appendix would ever disagree, the owning chapter wins and this appendix is regenerated. Illustrative material (the three configuration examples beyond the dashboard, and the protocol message examples) is marked as such; it is composed to conform to the owning schemas and carries no independent normative force. The shared-artifact obligations of [SRC-C N-02] — language-neutral event/command names, config/snapshot JSON Schemas, the capability profile, and the conformance corpus — are what make these republications byte-meaningful across AVUI/C++ and AVUI/Python: both implementations are tested against the artifacts named here through the parity gate of [file 15, §16.2.2].

### 17.1 State Machine Compendium

#### 17.1.1 Normative state machines in one reference

AVUI specifies six state machines whose transition legality is normative and corpus-tested: the application lifecycle, the view lifecycle (in two realizations), the provider lifecycle, the modal focus-trapping machine, the approval-overlay lifecycle, and the agent session lifecycle. They are collected here because verifiers, bindings authors, and control-plane consumers need one place to compare their invariants: every machine is explicit (transitions outside the matrix are rejected with a typed diagnostic naming current state and attempted operation), observable (each edge emits a named event or audit record carrying identity, reason, and a monotonic sequence number), and cleanup-attached (obligations attach to states, never to the path that reached them).

**FSM: application lifecycle** — owned by [file 03, §4.3.1]; enforced as AVUI-RUN-025 (transition matrix, typed error on illegal edge) and AVUI-RUN-026 (`app.lifecycle.changed` event on every edge; idempotent repeated stops).

**Table 17.1 — Application lifecycle states (republished from [file 03, §4.3.1])**

| State | Meaning | Permitted next states |
|---|---|---|
| `CREATED` | Object exists; backend not initialized; tree and providers may be constructed and configured. | `VALIDATING`, `FAILED`, `TERMINATED` |
| `VALIDATING` | Configuration, registrations, and tree invariants checked outside terminal mode. | `STARTING`, `FAILED`, `TERMINATED` |
| `STARTING` | Restoration hooks installed; backend initialized; capabilities discovered; theme resolved; tree mounts; providers initialize; first frame commits. | `RUNNING`, `STOPPING`, `FAILED` |
| `RUNNING` | Input, events, providers, layout, and rendering active. | `SUSPENDED`, `STOPPING`, `FAILED` |
| `SUSPENDED` | Terminal ownership and rendering paused (managed suspension). | `RUNNING`, `STOPPING`, `FAILED` |
| `STOPPING` | New work rejected; tasks/providers cancelled within grace; unmount and terminal restoration proceed. | `TERMINATED`, `FAILED` |
| `FAILED` | Fatal error recorded; cleanup obligations still apply. | `STOPPING`, `TERMINATED` |
| `TERMINATED` | Terminal restored; resources released. Absorbing. | — |

**Table 17.2 — Application lifecycle transition guards (republished from [file 03, §4.3.1])**

| Edge(s) | Guard and rule |
|---|---|
| `VALIDATING → STARTING` | Full validation pipeline of [file 07] completed without errors; no terminal interaction has occurred. |
| `STARTING → RUNNING` | First frame committed successfully; backend initialization failure goes to `FAILED` with restoration attempted first. |
| `RUNNING ⇄ SUSPENDED` | Managed-suspension contract of [file 03, §4.1.6]; resumption passes through full-frame repair. |
| `STARTING`/`RUNNING`/`SUSPENDED → STOPPING` | Quit command, host request, termination signal, end-of-input, or backend loss; shutdown reason recorded immutably at entry. |
| any non-terminal → `FAILED` | Fatal error; normal policy is `FAILED → STOPPING → TERMINATED`; direct `FAILED → TERMINATED` only when cleanup is complete or impossible. |
| repeated stop requests | No new transitions; correlated metadata is added to the in-flight shutdown. |
| `CREATED`/`VALIDATING → TERMINATED` | Abandon before terminal acquisition; no restoration required. |

**FSM: view lifecycle (isolation/warmth-enabled)** — owned by [file 03, §4.3.2]; enforced as AVUI-RUN-027 (six-state matrix, `view.state.changed` on every edge) with the simplified in-process machine as AVUI-RUN-028 [RAT §6].

**Table 17.3 — View lifecycle states, isolation/warmth-enabled (republished from [file 03, §4.3.2])**

| State | Rendered? | Data updates? | Worker alive? | Can become `ACTIVE`? |
|---|---|---|---|---|
| `ACTIVE` | Yes — displayed view | Yes | Yes (when isolation enabled) | — |
| `AVAILABLE` | No | Yes (kept warm) | Yes | Yes, directly |
| `UNAVAILABLE` | No | No | May be (restarting) | No — two-step via `AVAILABLE` |
| `INACTIVE` | No | No | No (reaped) | No — two-step via `AVAILABLE` (revive) |
| `WIP` | No | Yes | Yes | No — not until work completes |
| `TERMINATED` | No | No | No | Absorbing |

**Table 17.4 — View lifecycle transition matrix with guards (republished from [file 03, §4.3.2])**

| From → To | Named edge | Guard |
|---|---|---|
| `ACTIVE` → `AVAILABLE` | deactivate | Atomic switch: replacement view enters `ACTIVE` in the same commit; single full-damage repaint. |
| `AVAILABLE` → `ACTIVE` | activate | Zero-or-one `ACTIVE` invariant within the presentation scope. |
| `UNAVAILABLE`/`INACTIVE` → `AVAILABLE` | enable / revive | Two-step activation: worker spawn or rewarming and data-flow restart complete before any activation. |
| any non-terminal → `WIP` | begin guarded work | Reason and deadline recorded; exceeding `view.wip_timeout` (default 60 s) transitions to `UNAVAILABLE` and emits `view.wip.timeout`. |
| `WIP` → `AVAILABLE` | complete | Work finished within deadline. |
| `WIP` → `UNAVAILABLE` | fail | Deadline exceeded or work failed. |
| any non-terminal → `TERMINATED` | terminate | Absorbing; removal from the registry at end of frame, never mid-frame. |

Four invariants bind the matrix (AVUI-RUN-027): two-step activation (no direct edge from `UNAVAILABLE`/`INACTIVE` to `ACTIVE`); guarded `WIP` with reason, deadline, and timeout event; single-active-view with atomic switching, with per-view focus/scroll/selection/filter state preserved in the runtime-side view model per AVUI-RUN-043; and end-of-frame removal. Pure in-process deployments collapse the machine to `ACTIVE`/`INACTIVE`/`TERMINATED` with `UNAVAILABLE` expressed through the orthogonal availability dimension and `WIP` through the `LOADING` presentation (AVUI-RUN-028; mapping table in [file 03, §4.3.2]).

**FSM: provider lifecycle** — owned by [file 06, §7.1.2]; enforced as AVUI-DAT-006 (eight-state matrix), AVUI-DAT-007 (`provider.state.changed` event stream, bindable), and AVUI-DAT-008 (`FAILED` self-heals by slow probing and never discards last-good data).

**Table 17.5 — Provider lifecycle states (republished from [file 06, Table 7.2])**

| State | Meaning | Freshness consequence |
|---|---|---|
| `CREATED` | Configured and validated; no resources acquired. | No data; consumers see empty/loading presentation. |
| `STARTING` | Acquiring resources (process, file, socket, timer). | Loading presentation. |
| `READY` | Producing valid samples within the freshness policy. | Fresh (`good`). |
| `STALE` | Last-good value exists; no new good sample within `stale_after`. | Stale: last-good retained and marked. |
| `DEGRADED` | Recoverable errors or partial data; retry/backoff in progress. | Degraded indicator; last-good or partial data distinguishable. |
| `FAILED` | Retry budget exhausted; slow probing continues. | Error placeholder plus accessible diagnostic. |
| `STOPPING` | Stop or scope cancellation requested; resources releasing. | Data frozen until disposal. |
| `STOPPED` | Released and inactive. | No data flow; last-good retained only if the owning model keeps it. |

**Table 17.6 — Provider lifecycle transitions with guards (condensed from [file 06, Table 7.3])**

| Edge(s) | Trigger and guard |
|---|---|
| `CREATED → STARTING` | Start request; configuration validated and capabilities granted per [file 14]. |
| `STARTING → READY` | Resources acquired; scheduling or subscription active. |
| `STARTING → FAILED` | Initialization error classified non-transient, or retry budget exhausted before first success; partial acquisitions released in reverse order. |
| `READY ⇄ STALE` | Monotonic clock exceeds last-good + `stale_after` (guard: a last-good value exists) / new good sample arrives. |
| `READY`/`STALE → DEGRADED` | Recoverable failure with last-good retained, or first retry entered; in-flight run terminated per [file 06, §7.3.2]. |
| `DEGRADED → READY` | Good sample after recovery; retry/backoff state reset. |
| `DEGRADED → FAILED` | Consecutive failures reach `max_failures`; retry schedule replaced by the slow-probe schedule. |
| `FAILED → DEGRADED` / `FAILED → READY` | Probe attempt entered (guard: provider not stopped) / probe succeeds; counters and backoff reset. |
| any non-terminal → `STOPPING` | Stop request, scope cancellation, view-teardown policy, or application shutdown; provider scope cancelled with the process-group grace sequence. |
| `STOPPING → STOPPED` | Scope teardown complete or grace expired; final counters flushed to [file 13]. |
| `STOPPED → STARTING` | Explicit re-start (guard: provider still registered); treated as a fresh acquisition cycle. |

**FSM: modal focus trapping** — owned by [file 04, §5.6.2]; enforced as AVUI-FOC-005 (scope stack with history; empty-modal fallback; nested stacking; violation counting) with the ordered focus-event sequence of AVUI-FOC-006.

**Table 17.7 — Modal focus-trapping states (republished from [file 04, §5.6.2])**

| State | Meaning | Permitted next states |
|---|---|---|
| `UNTRAPPED` | No trapping scope active; focus roams the active view scope. | `TRAPPING` |
| `TRAPPING` | A modal overlay was pushed; the ordered focus-event sequence into the modal scope is in progress. | `TRAPPED`, `RESTORING` |
| `TRAPPED` | Focus confined to the modal scope; traversal wraps within it; activations outside it are rejected or dismiss-per-policy. | `TRAPPING` (nested modal), `RESTORING` |
| `RESTORING` | The modal was popped; focus is being restored from scope history. | `UNTRAPPED`, `TRAPPING` (another modal pending) |

**Table 17.8 — Modal focus-trapping transitions with guards (republished from [file 04, §5.6.2])**

| Edge(s) | Guard and rule |
|---|---|
| `UNTRAPPED → TRAPPING` | A modal overlay enters the overlay stack of [file 04, §5.2.8]; emits `focus.scope.pushed` with the scope identity. |
| `TRAPPING → TRAPPED` | Successful delivery to the declared initial target, else the first eligible widget in traversal order, else the scope root. |
| `TRAPPING → RESTORING` | No focusable content exists in the modal scope; emits the `focus.trap.empty` diagnostic. |
| `TRAPPED` (while trapped) | Focus requests or pointer activations targeting widgets outside the trapping scope are rejected and counted as `focus.trap.violation`; the reject-versus-dismiss policy is declared by the overlay per the [file 05] dialog contract. |
| `TRAPPED → TRAPPING` | A nested modal stacks; scopes form a strict stack unwound in reverse order. |
| `TRAPPED → RESTORING` | The modal is dismissed, completed, or cancelled. |
| `RESTORING → UNTRAPPED` | The remembered target is still eligible, else the deterministic relocation algorithm of AVUI-FOC-004 runs; emits `focus.scope.restored`. |
| `RESTORING → TRAPPING` | Another modal is pending. |

View switches suspend and restore the whole scope stack atomically with the view; a scope never outlives its view.

**FSM: approval overlay lifecycle** — owned by [file 09, §10.3.1]; enforced as AVUI-AGT-009 (lifecycle matrix, per-transition events with trace ID) and AVUI-AGT-012 (bounded timeout, default-deny, trusted-only allow-on-timeout, revocable remembered grants).

**Table 17.9 — Approval overlay states (republished from [file 09, Table 10.5])**

| State | Meaning | Entry artifacts |
|---|---|---|
| `REQUESTED` | Request created and queued; overlay not yet presented. | Request record: capability, arguments, origin identity, risk label, diff/preview reference, timeout policy, trace ID. |
| `PRESENTED` | Overlay topmost modal with focus trapping; awaiting decision. | Fully rendered request; focus on default action; visible countdown when a timeout applies. |
| `DECIDED` | Operator or policy produced a decision (`allow-once`, `deny`, or a remember outcome). | Immutable decision record with scope, timestamp, trace ID. |
| `TIMED_OUT` | Timeout expired undecided; configured default applied. | Decision record annotated `via: timeout-default`. |
| `WITHDRAWN` | Requester cancelled before decision. | Decision record annotated `via: withdrawn`; no grant issued. |

**Table 17.10 — Approval overlay transitions with guards (republished from [file 09, Table 10.6])**

| Edge(s) | Trigger and guard |
|---|---|
| — → `REQUESTED` | Capability check fails and policy requires consent ([file 14, §15.2.3]); request schema validated; requester scope alive; emits `approval.requested`. |
| `REQUESTED → PRESENTED` | Overlay becomes topmost eligible modal (guard: no higher-priority modal active per [file 04, §5.2.8]); focus trap installed, prior focus recorded. |
| `REQUESTED → DECIDED` | Policy auto-decision (guard: matching remembered grant at compatible scope); `approval.decided` with `via: policy`. |
| `PRESENTED → DECIDED` | Operator allow/deny with optional remember scope; focus restored; grant persisted when remembered. |
| `REQUESTED`/`PRESENTED → TIMED_OUT` | Monotonic timeout expires (guard: timeout policy declared, default 60 s); default decision is deny unless a trusted profile explicitly configures otherwise. |
| `REQUESTED`/`PRESENTED → WITHDRAWN` | Requester scope cancelled or request revoked (guard: not yet decided); overlay dismissed; no grant issued. |

`DECIDED`, `TIMED_OUT`, and `WITHDRAWN` are terminal; a still-needed denied operation is re-requested as a new request object. Presentation content is normative per AVUI-AGT-010: capability in the unified vocabulary, redacted arguments, diff/preview for mutations, origin identity, and a risk label from the closed set `low`/`moderate`/`high`, with agent-supplied annotations treated as presentation hints only.

**FSM: agent session lifecycle** — owned by [file 10, §11.2.2]; enforced as AVUI-CTL-013 (shared by both adapters; per-transition audit events) and AVUI-CTL-014 (state-attached, idempotent cleanup converging across transport loss, operator action, quarantine, and shutdown).

**Table 17.11 — Agent session states (republished from [file 10, Table 11.2])**

| State | Meaning | Cleanup obligation on entry |
|---|---|---|
| `CONNECTING` | Transport accepted; client not yet authenticated. | Bounded pre-auth allowance; connect timeout (default 10 s). |
| `NEGOTIATING` | Authenticated; versions, capabilities, grants under negotiation. | Negotiate timeout (default 10 s). |
| `ACTIVE` | Session may issue operations within its grants. | — (steady state). |
| `PAUSED` | Operator or policy suspended the session; operations queued or rejected, never executed. | Cancel in-flight cancellable operations; suspend subscriptions; retain grants. |
| `QUARANTINED` | Policy violation or anomaly; isolated pending operator review. | Cancel all in-flight operations; revoke capability tokens; drop subscriptions; preserve audit evidence and pending approvals. |
| `DISCONNECTED` | Terminal state. | Cancel remaining operations/scopes; drop subscriptions; release transport; flush and close the audit segment; withdraw pending approvals via `WITHDRAWN`. |

**Table 17.12 — Agent session transitions with guards (republished from [file 10, Table 11.3])**

| Edge(s) | Trigger and guard | Audit event |
|---|---|---|
| — → `CONNECTING` | Transport accepted (stdio spawn, HTTP stream, WebSocket, IPC port); guard: adapter enabled and profile admits the control plane. | `session.connecting` |
| `CONNECTING → NEGOTIATING` | Authentication succeeded; origin displayed to the operator where a UI exists. | `session.authenticated` |
| `CONNECTING → DISCONNECTED` | Auth failure, transport failure, or connect timeout. | `session.rejected` |
| `NEGOTIATING → ACTIVE` | Version/capability agreement (guard: negotiated version within the supported set); initial grants issued. | `session.active` |
| `NEGOTIATING → DISCONNECTED` | No compatible version, refused grants, or negotiate timeout. | `session.rejected` |
| `ACTIVE ⇄ PAUSED` | Operator pause via introspection UI or policy suspension / operator resume (guard: not quarantined). | `session.paused` / `session.resumed` |
| `ACTIVE`/`PAUSED → QUARANTINED` | Repeated capability denials, malformed-envelope flood, redaction-bypass attempt, or operator quarantine per [file 14] thresholds. | `session.quarantined` |
| `QUARANTINED → DISCONNECTED` | Operator review decision (guard: review recorded) or quarantine timeout. | `session.disconnected` (`via: quarantine-review`) |
| `ACTIVE`/`PAUSED`/`QUARANTINED → DISCONNECTED` | Client goodbye, transport loss, operator disconnect, or application shutdown. | `session.disconnected` |

Cross-machine reading notes: the approval overlay consumes decisions from the capability policy engine of [file 14, §15.2.3] and is shared by local actions and both protocol adapters ([RAT §4]); the agent session machine is an adapter-side correlation of one authenticated client identity, never a wire-protocol requirement (AVUI-MCP-012); and every machine's teardown converges on the aggregated cleanup ordering of [file 03, §4.3.3] (AVUI-RUN-030, AVUI-RUN-031).

**How the compendium is verified.** Each machine's owning chapter names an FSM transition corpus as its verification method: the application and view machines are exercised by unit/property transition corpora and the AC-01 exit-path matrix ([file 15, Table 16.7]), the provider machine by lifecycle corpora and the AC-04 freshness scenario, the focus machine by the AC-05 focus corpus, the approval machine by the AC-12 end-to-end approval flow, and the session machine by the AC-13/AC-14 protocol conformance suites. The corpus technique is uniform: enumerate every legal edge and assert the guard, the emitted event or audit record, and the state-attached cleanup; then enumerate representative illegal edges and assert the typed rejection carrying current state and attempted operation. Because both language realizations run the same corpora, the machines are also parity artifacts — a transition that is legal in AVUI/C++ and illegal in AVUI/Python is a parity-gate failure under AVUI-TEST-035, not a design divergence. Implementers writing bindings or adapters should treat the state names (uppercase), event names (dotted lowercase), and guard conditions of these tables as wire-visible constants: they appear in `app.lifecycle.changed`/`view.state.changed` payloads, in `provider.state.changed` streams, in approval audit records, and in control-plane `inspect` results, so external observers reconstructed from §17.4's schemas see exactly the states defined here.

### 17.2 Event, Command, and Keymap Reference

This section republishes the three language-neutral interaction registries that [SRC-C N-02] designates as shared artifacts: the event reference, the command reference, and the default keymap. All three are conformance-corpus inputs: AVUI/C++ and AVUI/Python emit, dispatch, and resolve the same names, and the parity gate of [file 15, §16.2.2] diffs them (AVUI-EVT-001, AVUI-TEST-035).

#### 17.2.1 Language-neutral event reference

Every occurrence is a normalized immutable record conforming to `avui.event/v1` (Schema 5.3 of [file 04, §5.6.4]; AVUI-EVT-001): `type`, `seq` (application-monotonic), `ts_ms` (monotonic milliseconds), `source`, `target` (`avui://` address or null), `payload` (JSON-serializable at emit time, AVUI-EVT-002), `modifiers`, `phase`, `handled`, `default_prevented`, `trace_id`. Phases are `capture`, `target`, `bubble`, or `direct`; routing runs capture → target → bubble over the effective binding set (AVUI-EVT-006). The `user.*` namespace is reserved for applications; the framework never emits there (AVUI-EVT-003). Table 17.13 consolidates the taxonomy of [file 04, Table 5.9] with the concrete event types defined across files 03–10.

**Table 17.13 — Event reference (owned by [file 04, Table 5.9]; concrete types per the owning chapters cited)**

| Category | Event types | Payload fields (essence) | Phases | Producer / owner |
|---|---|---|---|---|
| Lifecycle | `app.lifecycle.changed` | source state, target state, reason, sequence | direct | runtime [file 03, §4.3.1] |
| Lifecycle | `view.state.changed`, `view.activated`, `view.deactivated`, `view.available`, `view.unavailable`, `view.revived`, `view.wip.timeout`, `view.worker.died`, `view.terminated` | view identity, state pair, reason, sequence | direct | runtime [file 03, §4.3.2] |
| Lifecycle | `view.resized` | view identity, new dimensions, geometry epoch | direct | backend/runtime [file 04, §5.1.7] |
| Keyboard | `input.key.pressed`, `input.key.unhandled` | key name, modifier set, repeat flag | capture, target, bubble | input normalization [file 04, §5.6.5] |
| Text | `input.text` | committed UTF-8 text (grapheme-safe) | capture, target, bubble | input normalization [file 04, §5.6.5] |
| Paste | `input.paste` | bounded text, size, truncated flag (default cap 1 MiB) | capture, target, bubble | input normalization [file 04, §5.6.5] |
| Mouse | `input.mouse.pressed`, `input.mouse.moved`, `input.mouse.released`, `input.mouse.wheel` | position, button, delta, capture state | capture, target, bubble | input normalization [file 04, §5.6.5] |
| Focus | `focus.request`, `focus.out`, `focus.within`, `focus.in` | old/new target, scope, reason | `focus.request` direct and cancellable; `out`/`within`/`in` along the ordered focus chain | FocusManager [file 04, §5.6.2] |
| Focus | `focus.scope.pushed`, `focus.scope.restored`, `focus.trap.empty`, `focus.trap.violation` | scope identity, trap cause | direct | FocusManager [file 04, §5.6.2] |
| Command | `command.invoked`, `command.completed`, `command.failed`, `command.cancelled` | command ID, args digest, result/error, correlation/trace ID | direct | command router [file 04, §5.6.7] |
| Provider | `provider.state.changed`, `provider.sample` | provider address, state pair, reason, error digest; sample envelope reference | direct | provider manager [file 06, §7.1.2–7.1.3] |
| Timer | `timer.fired` | timer ID, scheduled/actual tick | direct | scheduler [file 03, §4.4.2] |
| Layout/widget diagnostics | `layout.oscillation`, `widget.collapsed`, `widget.error`, `runtime.queue.overflow` | participants, per-pass values, geometry epoch, event identity, error digest, lane and collapsed intent | direct | layout engine, event dispatcher, runtime queue [file 04], [file 03, §4.4.1] |
| Widget interaction | `widget.activated`, `text.changed`, `text.submitted`, `text.validation_failed`, `list.selection_changed`, `list.item_activated`, `list.filter_changed`, `table.sort_changed`, `table.selection_changed`, `table.cell_activated`, `table.filter_changed`, `tree.node_expanded`, `tree.node_collapsed`, `tree.selection_changed`, `tree.branch_error`, `select.chosen`, `form.value_changed`, `menu.invoked`, `palette.invoked`, `view.searched`, `view.follow_paused`, `view.follow_resumed`, `dialog.opened`, `dialog.closed`, `notification.posted`, `notification.acknowledged`, `notification.expired` | widget identity plus per-type payload (value, selection diff, sort key, item key, reason) | capture, target, bubble | widgets [file 05, per-widget contract paragraphs] |
| Approval | `approval.requested`, `approval.presented`, `approval.decided`, `approval.timed_out`, `approval.withdrawn` | request address, capability, outcome, scope, `via`, trace ID | direct | approval overlay [file 09, §10.3.1] |
| Agent session (audit) | `session.connecting`, `session.authenticated`, `session.rejected`, `session.active`, `session.paused`, `session.resumed`, `session.quarantined`, `session.disconnected` | session ID, client identity, reason, session sequence | direct (audit pipeline) | protocol adapters [file 10, §11.2.2] |
| Custom | `user.*` only | application-defined, JSON-serializable | capture, target, bubble, or direct | application code [file 04, Table 5.9] |

Payload field rules are inherited unchanged: payloads fail fast on non-serializable values at emit time; `handled` and `default_prevented` are mutable only during dispatch and immutable afterward; and `trace_id` correlates each event with command, provider, approval, and audit records across [file 10, §11.7.3] and [file 13].

Two consumption patterns make this table operational rather than descriptive. First, recording and replay: because every row's payload is JSON-serializable at emit time, the record/replay machinery of [file 13, §14.2] captures event streams verbatim and replays them against a headless runtime, and the golden display lists of AC-02 are a function of the replayed stream — so the event reference is simultaneously the input language of the test harness. Second, control-plane exposure: the `watch` operation of [file 10, Table 11.5] delivers change notifications whose payloads are derived from these same event records, and the event-pattern subscription surface of [file 04, §5.6.9] (`event-pattern @ tag-query`) filters them through the shared bounded predicate core of [file 08], so an external agent and a local subscriber evaluate identical filters against identical records. Emitters that need a type not listed here use the reserved `user.*` namespace; adding a framework type is a schema revision owned by [file 04], never an ad-hoc per-implementation extension (AVUI-EVT-003).

#### 17.2.2 Language-neutral command reference

Commands are semantic, namespaced actions with typed argument schemas, an explicit invocation context, a queryable enablement predicate, and handler precedence application-global → view/scope → widget-local (AVUI-CMD-001, AVUI-CMD-002; owned by [file 04, §5.6.7]). Keyboard, pointer, palette, declarative action, and external-agent invocation all converge on the same command (AVUI-EVT-012). Table 17.14 lists the framework command set; application-declared commands join the same namespace through the `commands:` section of [file 07, §8.2.1] and are referenced by registered name only. Enablement predicates are evaluated against the orthogonal state dimensions of [file 02, §3.4.1]; a disabled command reports its reason through command diagnostics rather than dispatching.

**Table 17.14 — Command reference (owned by [file 04, §5.6.7]; widget command sets per [file 05]; profile commands per [file 09])**

| Command ID | Typed arguments | Enablement rule (queryable) | Default binding | Owner |
|---|---|---|---|---|
| `app.quit` | none | Always enabled; reserved emergency path | `Ctrl-Q` (also `F10`) | [file 04, §5.6.6]; AVUI-EVT-009 |
| `app.suspend` | none | Backend supports managed suspension | none by default | [file 03, §4.1.6] |
| `app.diagnostics_dump` | `{ sink?: path }` | Always enabled; reserved emergency path | `Ctrl-\` | [file 04, §5.6.6]; AVUI-EVT-009 |
| `view.next`, `view.previous` | none | More than one view in the presentation scope | `Ctrl-Tab` / `Ctrl-Shift-Tab` | [file 04, §5.6.2]; AVUI-FOC-003 |
| `overlay.dismiss` | none | Topmost overlay is dismissible per its policy | `Esc` | [file 04, §5.2.8]; [file 05] dialog contract |
| `palette.open` | `{ query?: string }` | Command palette available in the active profile | profile-defined | [file 05]; [file 09, §10.5.3] |
| `widget.activate` | none | Focused widget is enabled, available, and declares an activation command | `Enter`, `Space`; pointer click (converged) | [file 05]; AVUI-EVT-012 |
| `text.insert`, `text.delete`, `text.move_cursor`, `text.select` | `{ text }` / `{ count, unit }` / `{ target, domain }` / `{ range, domain }` — positions declare a Table 3.4 index domain | Editable text widget focused and not `read_only` | typing, Backspace/Delete, cursor keys, Shift+cursor | [file 05] text-input contract |
| `text.copy`, `text.cut`, `text.paste` | none / none / `{ payload?: bounded text }` | Selection exists (`copy`/`cut`); clipboard capability granted (`paste`) | `Ctrl+C` with active selection (`copy` per [file 09, Table 10.8]); paste per platform chord | [file 05]; [file 09, §10.4.1] |
| `text.submit` | none | Validator passes or is absent | `Enter` (single-line input) | [file 05] text-input contract |
| `list.cursor_next`, `list.cursor_prev`, `list.cursor_page`, `list.cursor_home`, `list.cursor_end` | `{ count?: uint }` | List model non-empty | `Up`/`Down`, `PageUp`/`PageDown`, `Home`/`End` | [file 05] list contract |
| `list.select_toggle`, `list.select_all`, `list.select_clear` | `{ key?: stable-key }` | Selection mode is `single` or `multi` | `Space` (toggle), profile chords for all/clear | [file 05] list contract |
| `list.filter`, `list.filter_clear` | `{ pattern, mode?: regex\|substring\|fuzzy }` | Filterable list; filter modes per declaration | profile-defined | [file 05] list contract |
| `list.sort_cycle`, `table.sort` | — / `{ widget, key, direction?: asc\|desc\|natural }` | Sortable column set non-empty | document-declared (worked example [file 07, §8.6.5]) | [file 05] list/table contracts |
| `table.resize_column` | `{ column, width }` | Column resizable | pointer drag on header separator | [file 05] table contract |
| `view.scroll_to`, `view.scroll_page` | `{ offset: { row, column? } }\|{ anchor, column? }` / `{ direction, count? }` | Scrollable content exceeds viewport | wheel, `PageUp`/`PageDown` | [file 05] text-view contract; [file 10] cross-widget position contract |
| `view.search`, `view.search_next`, `view.search_prev` | `{ pattern }` / none / none | Searchable text view | profile-defined | [file 05] text-view contract |
| `view.toggle_wrap`, `view.follow_toggle` | none | Text view with `wrap`/`follow` support | profile-defined | [file 05] text-view contract |
| `model.export` | `{ format, target }` | Model exportable; `data.export` capability granted | none (palette/command surface) | [file 05]; [file 13, §14.1.3] |
| `dialog.accept`, `dialog.cancel` | none | Dialog open; `accept` requires valid form state where applicable | `Enter` / `Esc` | [file 05] dialog contract |
| `menu.invoke` | `{ item }` | Menu open; item enabled | `Enter`; mnemonic keys | [file 05] menu contract |
| `notifications.dismiss`, `notifications.dismiss_all`, `notifications.open_history` | `{ id? }` / none / none | Notification present / history non-empty | profile-defined | [file 05] notifications contract |
| `status.refresh` | none | Owning provider restartable (`STOPPED → STARTING`) | profile-defined | [file 05] status-bar contract |
| `session.new` | none | Agent/REPL profile active | profile-defined | [file 09, §10.4.2] |
| `tool.cancel`, `tool.retry` | `{ toolCallId }` | Inspector row `running` (cancel) or terminal with capability grant (retry re-enters the approval path) | profile chords | [file 09, §10.3.2] |
| `task.cancel`, `task.retry` | `{ node }` | Graph node in `running`/`pending` (cancel) or `failed`/`cancelled` (retry) | profile chords | [file 09, §10.3.4] |
| `approval.allow`, `approval.deny`, `approval.cycle_scope`, `approval.toggle_details` | `{ scope?: once\|session\|scoped\|remembered }` | Approval overlay `PRESENTED`; `remembered` only where the trust stance permits | overlay chords; `Esc` denies (never allows) | [file 09, §10.3.1]; AVUI-AGT-011 |

The control-plane operation catalog of [file 10, Table 11.5] (`inspect`, `list`, `get`, `watch`, `command.invoke`, `property.set`, `focus.set`, `selection.apply`, `scroll.to`, `input.inject`, `provider.refresh`, `binding.update`, `model.export`, `snapshot.capture`, `snapshot.restore`, `approval.decide`, `lifecycle.control`) is a distinct, closed registry: operations are invoked through the `avui.control/v1` envelope (§17.4.1), carry side-effect levels S0–S3 and capability requirements, and dispatch into the same command system. `command.invoke` is the bridge row; externally invocable commands or public aliases must opt in as `safe` or `provider`, while the default `local` exposure is rejected before consent routing.

#### 17.2.3 Default keymap per layer

Bindings resolve through the two-phase rule of [file 04, §5.6.6 and §5.6.8]: first the effective binding set is computed per the layer precedence of [file 04, §5.6.8, Table 5.10] (framework defaults < application < view < modal/scope < widget < user overrides; a higher layer shadows a lower layer for the same key in the same scope; a non-matching context predicate neither fires nor shadows), then capture/target/bubble routing per [file 04, §5.6.6] consults only the effective set. Two bindings for the same key in the same layer and scope are a configuration error naming both sources (AVUI-CMD-004). The reserved emergency bindings are always present in the effective set and are evaluated by the runtime before any widget handler (AVUI-EVT-009).

**Table 17.15 — Default keymap by layer (owned by [file 04, Tables 5.9–5.10]; cancellation chords owned by [file 09, Table 10.8])**

| Layer | Chord (default) | Dispatched command / effect | Configurable? |
|---|---|---|---|
| Reserved emergency | `Ctrl-Q`, `F10` | `app.quit` — orderly shutdown per [file 03, §4.3.3] | No — never shadowed or overridden (AVUI-EVT-009) |
| Reserved emergency | `Ctrl-\` | `app.diagnostics_dump` — diagnostics capture even when a widget misbehaves | No (AVUI-EVT-009) |
| Framework defaults | `Tab` / `Shift-Tab` | Focus traversal forward/backward, wrapping at the scope boundary (AVUI-FOC-003) | Yes — user overrides layer |
| Framework defaults | `Ctrl-Tab` / `Ctrl-Shift-Tab` | `view.next` / `view.previous` | Yes |
| Framework defaults | `Enter`, `Space` | `widget.activate` (converged with pointer click) | Yes |
| Framework defaults | `Esc` | `overlay.dismiss` for the topmost dismissible surface | Yes (profile policy refines; see below) |
| Application | `s` (worked example) | Document-declared command (`command:sort-newest` of [file 07, §8.6.5]) | Yes — declared in `keymaps:` |
| View | view-local chords | View switching and view-local commands declared per view | Yes |
| Modal / scope | `Enter` / `Esc` | `dialog.accept` / `dialog.cancel`; menu navigation within the scope | Yes |
| Widget (text input) | typing, `Backspace`, `Delete`, `Home`, `End`, cursor keys, `Shift`+cursor | `text.insert`, `text.delete`, `text.move_cursor`, `text.select` (grapheme-domain positions) | Yes |
| Widget (list/table) | `Up`/`Down`, `PageUp`/`PageDown`, `Home`/`End`, `Space` | `list.cursor_*`, `list.select_toggle` | Yes |
| Agent/REPL profile | `Ctrl+C` with active selection | `text.copy` — copy and clear the selection; never interrupts (AVUI-AGT-016) | Yes (AVUI-AGT-017) |
| Agent/REPL profile | `Ctrl+C`, no selection, turn/foreground running | Interrupt: scope-cancels the agent turn or foreground command; transcript block marked `CANCELLED`; second press within 1 monotonic second opens the force-quit confirmation (AVUI-RUN-032, AVUI-AGT-016) | Yes |
| Agent/REPL profile | `Ctrl+C`, idle | No-op with status hint; second press within 1 s opens the force-quit confirmation | Yes |
| Agent/REPL profile | `Esc` | Close/cancel the innermost dismissible surface; on an approval overlay, deny — with the decision recorded | Yes |
| Agent/REPL profile | `Ctrl+Q` | Orderly quit with one unsaved-state prompt where opt-in session state exists | Yes |
| Agent/REPL profile | `Ctrl+\` (POSIX SIGQUIT delivery) | Last-resort force-quit confirmation; hard teardown only if the confirmation itself is unreachable | Yes |
| User overrides | any | Deployment remapping of any non-reserved binding | Highest precedence; same-key same-scope duplicates are a configuration error |

The one-second double-press window is measured on the monotonic clock ([file 03, §4.4.4]); terminal-delivered `SIGINT`/console control events are translated into runtime-queue input events — signal handlers perform only async-signal-safe flag/self-pipe work — so no cancellation path lands mid-frame or leaves the terminal unrestored (AVUI-AGT-017, AVUI-REL-013).

### 17.3 Configuration and Schema Reference

#### 17.3.1 Four worked configuration examples in YAML and JSON

The four documents below exercise the `avui.app/v1` section set of [file 07, Table 8.2] across the six named profiles of [file 07, Table 8.6]. YAML 1.2 and JSON are equal serializations of one data model (AVUI-CFG-003; D-03, C-05): each pair is byte-different but model-identical, and `config normalize` reduces both members of a pair to the same canonical model (AVUI-CFG-029). The dashboard example is republished from [file 07, §8.6.5]; the agent-repl, hybrid, and restricted examples are illustrative compositions marked as such — every key they use is owned by the cited chapter, and they add no semantics.

**Worked example 1 — system dashboard (`dashboard` profile; republished from [file 07, §8.6.5]).** A two-provider dashboard: a clock label and a command-fed metrics table in argv form (an executable artifact per AVUI-CFG-001).

```yaml
# metrics.app.yaml — YAML 1.2 ergonomic authoring serialization
schema: avui.app/v1
application:
  name: Host Metrics
  id: com.example.host-metrics
  profile: dashboard
providers:
  clock: { type: timer, interval: 1.0, stale_after: 2.0 }   # scheduling fields per file 06, Table 7.9 (seconds)
  host-metrics:
    type: command                         # argv form; executable artifact (AVUI-CFG-001)
    argv: [/usr/bin/vmstat, "1"]
    interval: 2.0
    parser: { kind: jsonl }
    stale_after: 5.0
models:
  metrics:
    type: table
    key: ts
    buffer: { capacity: 1000, eviction: drop-oldest }
bindings:
  - { id: clock_text, source: provider:clock, target: widget:clock-label.text }
  - { id: metrics_feed, source: provider:host-metrics, target: model:metrics.rows, merge: upsert, on_error: keep-last-good }
views:
  main:
    children:
      - { type: label, id: clock-label }
      - { type: table, id: metrics-table, model: model:metrics }
commands:
  sort-newest: { command: command:table.sort, args: { widget: metrics-table, key: ts, direction: descending } }
keymaps:
  - { key: "s", command: command:sort-newest }
persistence:
  fields: [{ key: metrics-table.columns, type: column-widths, default: auto, sensitivity: public }]
```

```json
{
  "schema": "avui.app/v1",
  "application": {"name": "Host Metrics", "id": "com.example.host-metrics", "profile": "dashboard"},
  "providers": {
    "clock": {"type": "timer", "interval": 1.0, "stale_after": 2.0},
    "host-metrics": {"type": "command", "argv": ["/usr/bin/vmstat", "1"], "interval": 2.0, "parser": {"kind": "jsonl"}, "stale_after": 5.0}
  },
  "models": {"metrics": {"type": "table", "key": "ts", "buffer": {"capacity": 1000, "eviction": "drop-oldest"}}},
  "bindings": [
    {"id": "clock_text", "source": "provider:clock", "target": "widget:clock-label.text"},
    {"id": "metrics_feed", "source": "provider:host-metrics", "target": "model:metrics.rows", "merge": "upsert", "on_error": "keep-last-good"}
  ],
  "views": {"main": {"children": [
    {"type": "label", "id": "clock-label"},
    {"type": "table", "id": "metrics-table", "model": "model:metrics"}
  ]}},
  "commands": {"sort-newest": {"command": "command:table.sort", "args": {"widget": "metrics-table", "key": "ts", "direction": "descending"}}},
  "keymaps": [{"key": "s", "command": "command:sort-newest"}],
  "persistence": {"fields": [{"key": "metrics-table.columns", "type": "column-widths", "default": "auto", "sensitivity": "public"}]}
}
```

**Worked example 2 — agent-repl session (`agent-repl` profile; illustrative).** An agent harness composed from the profile widgets of [file 09]: a streaming transcript fed by a bounded channel provider, a prompt composer, a tool-call inspector, and opt-in session persistence with transcript content off by default (AVUI-AGT-018). No command providers are declared, so the document is not an executable artifact; the agent connection arrives through a channel provider whose endpoint is environment-supplied.

```yaml
# agent-console.app.yaml — illustrative; profile per file 07 Table 8.6, widgets per file 09
schema: avui.app/v1
application:
  name: Agent Console
  id: com.example.agent-console
  profile: agent-repl
settings:
  target_fps: 30
  unknown_keys: error
  agent_model: { provider: provider:agent-stream, parameters: {} }
providers:
  agent-stream:
    type: channel                    # bounded streaming channel per file 06, §7.2/§7.5
    buffer: { capacity: 4096, eviction: drop-oldest }
    stale_after: 10.0
models:
  transcript:
    type: stream                     # bounded append-only stream per file 06, Table 7.18
    buffer: { capacity: 10000, eviction: drop-oldest }
bindings:
  - { id: transcript_feed, source: provider:agent-stream, target: model:transcript.append, on_error: keep-last-good }
views:
  main:
    children:
      - { type: agent-transcript, id: transcript, model: model:transcript, persist_content: false }
      - { type: agent-composer, id: composer, persist_history: true, persist_draft: false }
      - { type: agent-tool-inspector, id: tools }
      - { type: status-bar, id: status }
keymaps:
  - { key: "ctrl+c", command: command:text.copy, when: "selection.active" }   # profile default per file 09, Table 10.8
# The profile owns session/layout/model/viewport fields. Transcript content and
# composer draft remain explicitly off; history remains explicitly on.
```

```json
{
  "schema": "avui.app/v1",
  "application": {"name": "Agent Console", "id": "com.example.agent-console", "profile": "agent-repl"},
  "settings": {"target_fps": 30, "unknown_keys": "error", "agent_model": {"provider": "provider:agent-stream", "parameters": {}}},
  "providers": {"agent-stream": {"type": "channel", "buffer": {"capacity": 4096, "eviction": "drop-oldest"}, "stale_after": 10.0}},
  "models": {"transcript": {"type": "stream", "buffer": {"capacity": 10000, "eviction": "drop-oldest"}}},
  "bindings": [
    {"id": "transcript_feed", "source": "provider:agent-stream", "target": "model:transcript.append", "on_error": "keep-last-good"}
  ],
  "views": {"main": {"children": [
    {"type": "agent-transcript", "id": "transcript", "model": "model:transcript", "persist_content": false},
    {"type": "agent-composer", "id": "composer", "persist_history": true, "persist_draft": false},
    {"type": "agent-tool-inspector", "id": "tools"},
    {"type": "status-bar", "id": "status"}
  ]}},
  "keymaps": [{"key": "ctrl+c", "command": "command:text.copy", "when": "selection.active"}]
}
```

**Worked example 3 — hybrid application (`trusted` profile; illustrative).** One application combining an operations dashboard view with an agent console view, exposing a least-privilege MCP server over stdio. The `control` enable block validates only because the selected profile admits the control plane and the deployment grants trusted stance (AVUI-CLI-013); the capability list is explicit, and enabling the adapter grants nothing beyond it ([SRC-C N-62]).

```yaml
# hybrid-ops.app.yaml — illustrative; control keys per file 07 §8.6.3, semantics per file 10
schema: avui.app/v1
application:
  name: Hybrid Ops Console
  id: com.example.hybrid-ops
  profile: trusted
settings: { target_fps: 30, capabilities: [process.execute] }
providers:
  fleet-metrics:
    type: command                    # executable artifact: displayed before execution (AVUI-SEC-012)
    argv: [/usr/local/bin/fleetstat, "--json"]
    interval: 5.0
    parser: { kind: jsonl }
    stale_after: 15.0
  agent-stream: { type: channel, buffer: { capacity: 4096, eviction: drop-oldest }, stale_after: 10.0 }
models:
  fleet: { type: table, key: host, buffer: { capacity: 5000, eviction: drop-oldest } }
  transcript: { type: stream, buffer: { capacity: 10000, eviction: drop-oldest } }
bindings:
  - { id: fleet_feed, source: provider:fleet-metrics, target: model:fleet.rows, merge: upsert, on_error: keep-last-good }
  - { id: transcript_feed, source: provider:agent-stream, target: model:transcript.append, on_error: keep-last-good }
views:
  ops:
    children:
      - { type: table, id: fleet-table, model: model:fleet }
      - { type: status-bar, id: ops-status }
  agent:
    children:
      - { type: agent-transcript, id: transcript, model: model:transcript }
      - { type: agent-composer, id: composer }
control:
  mcp:
    enabled: true                    # validation error under restricted/inspect-only stance (AVUI-CLI-013)
    transport: stdio                 # local default per file 10, Table 11.9
    capabilities: [tree.read, state.read, command.invoke]
persistence:
  fields: [{ key: layout.state, type: layout-state, default: null, sensitivity: internal }]
```

```json
{
  "schema": "avui.app/v1",
  "application": {"name": "Hybrid Ops Console", "id": "com.example.hybrid-ops", "profile": "trusted"},
  "settings": {"target_fps": 30, "capabilities": ["process.execute"]},
  "providers": {
    "fleet-metrics": {"type": "command", "argv": ["/usr/local/bin/fleetstat", "--json"], "interval": 5.0, "parser": {"kind": "jsonl"}, "stale_after": 15.0},
    "agent-stream": {"type": "channel", "buffer": {"capacity": 4096, "eviction": "drop-oldest"}, "stale_after": 10.0}
  },
  "models": {
    "fleet": {"type": "table", "key": "host", "buffer": {"capacity": 5000, "eviction": "drop-oldest"}},
    "transcript": {"type": "stream", "buffer": {"capacity": 10000, "eviction": "drop-oldest"}}
  },
  "bindings": [
    {"id": "fleet_feed", "source": "provider:fleet-metrics", "target": "model:fleet.rows", "merge": "upsert", "on_error": "keep-last-good"},
    {"id": "transcript_feed", "source": "provider:agent-stream", "target": "model:transcript.append", "on_error": "keep-last-good"}
  ],
  "views": {
    "ops": {"children": [
      {"type": "table", "id": "fleet-table", "model": "model:fleet"},
      {"type": "status-bar", "id": "ops-status"}
    ]},
    "agent": {"children": [
      {"type": "agent-transcript", "id": "transcript", "model": "model:transcript"},
      {"type": "agent-composer", "id": "composer"}
    ]}
  },
  "control": {"mcp": {"enabled": true, "transport": "stdio", "capabilities": ["tree.read", "state.read", "command.invoke"]}},
  "persistence": {"fields": [{"key": "layout.state", "type": "layout-state", "default": null, "sensitivity": "internal"}]}
}
```

**Worked example 4 — restricted-mode deployment (`restricted` profile; illustrative).** A presentation-only kiosk document suitable for unknown-origin content per the default posture of D-20: built-in providers only, no shell, no network, no plugins, no control plane ([file 07, Table 8.6]; AVUI-SEC-010, AVUI-CFG-025).

```yaml
# kiosk.app.yaml — illustrative; restricted profile per file 07, §8.4
schema: avui.app/v1
application:
  name: Lobby Status Kiosk
  id: com.example.lobby-kiosk
  profile: restricted
settings: { target_fps: 15, unknown_keys: error }
providers:
  clock: { type: timer, interval: 1.0, stale_after: 2.0 }  # built-in pull provider
  announcements:
    type: file                                     # document-adjacent, bounded include root
    path: ./announcements.json
    mode: read
    interval: 5.0
    stale_after: 15.0
    parser: { kind: json }
models:
  notices: { type: keyed-list, key: id }
bindings:
  - { id: clock_text, source: provider:clock, target: widget:clock-label.text }
  - { id: notices_feed, source: provider:announcements, target: model:notices.items, merge: replace }
views:
  main:
    children:
      - { type: label, id: clock-label }
      - { type: list-view, id: notice-list, model: model:notices, selection: none }
# no commands, no keymaps beyond defaults, no plugins, no control block:
# shell/network/plugin sections would be validation errors in this stance (AVUI-CFG-002, AVUI-SEC-010)
```

```json
{
  "schema": "avui.app/v1",
  "application": {"name": "Lobby Status Kiosk", "id": "com.example.lobby-kiosk", "profile": "restricted"},
  "settings": {"target_fps": 15, "unknown_keys": "error"},
  "providers": {
    "clock": {"type": "timer", "interval": 1.0, "stale_after": 2.0},
    "announcements": {"type": "file", "path": "./announcements.json", "mode": "read", "interval": 5.0, "stale_after": 15.0, "parser": {"kind": "json"}}
  },
  "models": {"notices": {"type": "keyed-list", "key": "id"}},
  "bindings": [
    {"id": "clock_text", "source": "provider:clock", "target": "widget:clock-label.text"},
    {"id": "notices_feed", "source": "provider:announcements", "target": "model:notices.items", "merge": "replace"}
  ],
  "views": {"main": {"children": [
    {"type": "label", "id": "clock-label"},
    {"type": "list-view", "id": "notice-list", "model": "model:notices", "selection": "none"}
  ]}}
}
```

Observable verification of all four pairs: `avui validate` on either serialization yields identical diagnostics; the dashboard and hybrid documents are classified as executable artifacts before any execution (AVUI-SEC-012); the restricted document runs without any trust grant; and the hybrid document's `control` block is reported by `avui inspect --format json` exactly as declared.

#### 17.3.2 Reference schema skeletons

The four schema skeletons below are the shared serialization contracts of [SRC-C N-02, C-01]. Each names its owning chapter; the generated JSON Schemas published by `avui schema --kind` (AVUI-CLI-012) are the machine-readable form of the same models.

**Schema 17.1 — `avui.app/v1` reference skeleton (owned by [file 07, §8.2.1, Schema 8.1]).**

```yaml
schema: avui.app/v1                 # required, exact match (AVUI-CFG-004)
application:                        # required
  name: string                      # display name
  id: string                        # stable reverse-domain identifier
  profile: core|dashboard|agent-repl|embedded-minimal|restricted|trusted   # closed set (AVUI-CFG-024)
  version: string                   # optional; application SemVer, informational
imports:                            # optional; bounded, cycle-detected, network off by default
  - { from: relative-path|pkg:name@range, as: alias }
settings: { target_fps: int, persist: bool, log: path, colors: enum,
            unknown_keys: error|warn, capabilities: [string] }
providers:  { <name>: { type: static|callable|timer|file|command|command-stream|system|channel|combined|test, ... } }
models:     { <name>: { type: <model-kind>, key?: string, buffer?: {capacity, eviction} } }
transforms: { <name>: { ...restricted grammar per file 06, §7.6.3... } }
bindings:   [ { id: string, source: ref, target: ref, direction?, transform?, on_null?, on_error?, merge?, stale_after?, queue?: {depth, overflow} } ]
commands:   { <name>: { command: command:<registered-name>, args: {...}, capabilities?: [capability-id] } }   # requirements add across aliases; no serialized callables (AVUI-SEC-001)
keymaps:    [ { key: chord, command: command:<name>, when: selector } ]
themes:     [ { name|path, styles: {...} } ]
views:      { <view-name>: { children|slots: [ { type: <widget-kind>, id: string, ... } ] } }
persistence: { fields: [ { key, type, default, sensitivity: public|internal|sensitive|secret } ], path?: path, max_size_bytes?: integer, write_interval?: seconds, multi_instance?: disable|per-instance }
plugins:    [ { name, version: range } ]
control:    { mcp: { enabled: false }, ahp: { enabled: false } }   # disabled by default; AVUI-CLI-013
```

Validation constraints (all owned by [file 07]): top-level keys are a closed set (AVUI-CFG-007); only `schema` and `application` are required; unknown keys follow `settings.unknown_keys`; mixed coordinate spellings are a validation error (AVUI-DOM-004); type names resolve only through typed registries (AVUI-DOM-001, [file 13, §14.3.1]); and the ten-stage validation pipeline runs entirely without terminal I/O, provider execution, or plugin loading (AVUI-CFG-028).

**Schema 17.2 — `avui.snapshot/v1` reference skeleton (owned by [file 13, §14.1.1, Schema 14.1]).**

```json
{
  "$schema": "avui.snapshot/v1",
  "snapshot_id": "snap_01JZK4…",
  "app": "agent-console",
  "created_ms": 1787702400123,
  "app_version": "1.4.2",
  "sections": {
    "agent-session": { "schema": "avui.session/v1", "version": 3, "fields": { "…": "…" } },
    "widgets":        { "schema": "avui.widgets/v1", "version": 1, "fields": { "…": "…" } }
  },
  "integrity": { "algorithm": "sha256", "digest": "sha256:7f3c…" }
}
```

Field and validation contract (owned by [file 13]; AVUI-SER-001…008): JSON only — YAML snapshots are never accepted or produced; `app` binds the snapshot to one application identity and a mismatch rejects without partial restore; `sections` carries only opt-in declared fields classified per the four sensitivity classes (secret-classified values never reach the serializer); section schemas carry monotonic integer versions with registered migration chains, and a newer-than-supported section is skipped with a diagnostic; `integrity.digest` commits to the canonical serialization of everything except `integrity` and is verified before any value is applied; restore is two-phase (builder-available values before tree construction, stable-ID application after mount) and completes before the first interactive frame; entries addressing absent stable IDs are ignored with a counted, listed diagnostic.

**Schema 17.3 — Implementation capability profile `avui.capability/v1` (owned by [file 10, §11.8.3, Schema 11.3]).**

```json
{
  "profile": "avui.capability/v1",
  "implementation": { "name": "AVUI/Python", "version": "1.0.0", "runtime": "3.11+" },
  "controlPlane": {
    "envelopeVersions": ["avui.control/v1"],
    "operations": ["inspect", "list", "get", "watch", "command.invoke", "property.set",
                   "focus.set", "selection.apply", "scroll.to", "input.inject",
                   "provider.refresh", "binding.update", "model.export",
                   "snapshot.capture", "snapshot.restore", "approval.decide", "lifecycle.control"],
    "maxEnvelopeBytes": 262144
  },
  "protocols": {
    "mcp": { "present": true, "baseline": "2026-07-28", "compat": ["2025-11-25"],
             "transports": ["stdio", "streamable-http"], "extensions": [] },
    "ahp": { "present": true, "versions": ["0.8.0"], "transports": ["websocket", "message-port"] }
  },
  "grants": ["tree.read", "state.read", "command.invoke", "property.write", "input.inject",
             "provider.exec", "fs.read", "fs.write", "net.access", "secret.reveal",
             "data.export", "lifecycle.control", "approval.manage"],
  "limits": { "maxSessions": 8, "maxSubscriptionsPerSession": 64,
              "timeoutBoundsMs": { "min": 500, "max": 300000 } },
  "deviations": [
    { "id": "PY-001",
      "statement": "AVUI-AHP-013: message-port transport unavailable on Windows; IPC socket used",
      "reason": "platform" }
  ]
}
```

Contract notes (owned by [file 10]): `controlPlane.operations` lists every Table 11.5 operation the build serves per the catalog-closure rule of AVUI-CTL-017; `protocols.*.present` reflects the build gates of [file 10, §11.1.1]; `mcp.compat` declares optional 2025-11-25 compatibility per AVUI-MCP-009; `limits` lets test harnesses negotiate instead of probe; and `deviations` is the machine-readable record for recommended-level deviations ([file 00, §1.1.1]) and for the parity obligations of AVUI-MCP-015/AVUI-AHP-015 and AVUI-TEST-036 — each entry names the affected requirement ID, the deviation, and a cause class. Profiles are emitted by `doctor`/`inspect --format json` and diffed in CI across the two implementations.

**Schema 17.4 — Selection set `avui.selection/v1` (owned by [file 08, §9.4.1, Schema 9.1]).**

```json
{
  "$schema": "avui.selection/v1",
  "id": "set_8f21",
  "name": "prod-fleet",
  "address": "avui://app/ops/selection/prod-fleet",
  "mode": "frozen",
  "query": "*@prod,!deprecated",
  "provenance": "config",
  "created": { "seq": 1042, "ts_ms": 88123 },
  "revision": 0,
  "generation": 77,
  "members": [
    { "widget": "host-01", "address": "avui://app/ops/view/main/widget/host-01",
      "reasons": ["tag:prod"], "rank": 3 }
  ],
  "stats": { "matched": 12, "dangling": 1 }
}
```

Field and validation contract (owned by [file 08]; AVUI-TAG-016…018): `mode` is `live` or `frozen`; a frozen set's members are captured as stable widget IDs and never change, with unmounted members reported in `stats.dangling` and skipped by group operations; a live set re-resolves against the current tag-index generation on access and bumps `revision` exactly when membership changes; `provenance` is the closed authority set `config`/`code`/`theme`/`plugin`; `query` is normalized selector text compiled through the shared bounded predicate core of [file 08, §9.2.3]; each member carries its membership `reasons` and a document-order `rank` that fixes output order (AVUI-DOM-008); names are unique per Application and duplicates are rejected naming both claimants.

### 17.4 Protocol and API Reference

#### 17.4.1 MCP/AHP schemas and message examples

All protocol content in this section is owned by [file 10] and republished here as the single lookup surface for adapter implementers. Baselines are pinned by [RAT §3]: MCP specification **2026-07-28** over JSON-RPC 2.0 with stateless self-contained requests, and AHP specification **0.8.0** (2026-08-17) with SemVer protocol negotiation, channel stability checks, and graceful degradation. Both adapters are `optional-capability`, disabled by default (AVUI-CTL-008), and translate into — never around — the protocol-neutral control plane (AVUI-CTL-011).

**Schema 17.5 — Control-plane operation envelope `avui.control/v1` as a JSON Schema skeleton (owned by [file 10, §11.3.1, Schema 11.1]).**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://avui.dev/schemas/avui.control/v1",
  "title": "AVUI control-plane operation envelope",
  "type": "object",
  "required": ["envelope", "id", "method", "target", "arguments", "traceId"],
  "properties": {
    "envelope":   { "const": "avui.control/v1",
                    "description": "Envelope schema version; additive within v1; unknown majors rejected with envelope.unsupported-version" },
    "id":         { "type": "string", "description": "Unique per issuing session" },
    "method":     { "type": "string", "enum": ["inspect", "list", "get", "watch", "command.invoke",
                    "property.set", "focus.set", "selection.apply", "scroll.to", "input.inject",
                    "provider.refresh", "binding.update", "model.export", "snapshot.capture",
                    "snapshot.restore", "approval.decide", "lifecycle.control", "config.reload"] },
    "target":     { "type": "string", "description": "avui:// address per file 02, Schema 3.1; list/inspect may address the bare application scope" },
    "arguments":  { "type": "object", "description": "Validated against the operation's argument schema before capability checks are acted on" },
    "capabilityToken": { "type": "string",
                    "description": "Required for all operations except inspect/list under the inspect-only baseline; unforgeable, session-bound, revocable" },
    "traceId":    { "type": "string" },
    "sessionId":  { "type": "string", "description": "Required for adapter-issued envelopes; internal consumers use the reserved session 'internal'" },
    "timeoutMs":  { "type": "integer", "minimum": 500, "maximum": 300000,
                    "description": "Overrides the catalog default within the operation's declared bounds; clamped to the bound" },
    "cancellationToken": { "type": "string", "description": "Names a cancellation scope per file 03, §4.4.2" },
    "idempotencyKey":  { "type": "string", "description": "Deduplicates retries of non-idempotent operations within the session" }
  },
  "additionalProperties": true
}
```

Envelope invariants (AVUI-CTL-015…017): required fields are validated before execution; unresolvable or expired targets produce `address.unresolvable` with no structural-path fallback; evolution is additive within a major version — receivers ignore unknown fields (hence `additionalProperties: true`), operations are added only additively, and removing an operation or tightening a result schema requires a new major; the maximum serialized envelope defaults to 256 KiB (per-operation overrides declared in the catalog entry; [file 14, §15.2.1]) with oversized envelopes rejected before argument parsing.

**`avui.control.config.reload/v1` request/result skeleton (owned by [file 10, §11.3.2, `config.reload`]; new per ADR-0002; the published JSON Schema artifact is `schemas/avui.control.config.reload.v1.schema.json`).**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://avui.dev/schemas/avui.control.config.reload/v1",
  "title": "AVUI validated configuration reload request and result",
  "type": "object",
  "required": ["arguments"],
  "properties": {
    "arguments": {
      "type": "object",
      "additionalProperties": false,
      "required": ["document", "documentDigest"],
      "properties": {
        "document":       { "type": "object", "description": "Canonical serialization of the new avui.app/v1 document (the form `avui config normalize` emits, --set interpolation applied)" },
        "documentDigest": { "type": "string", "pattern": "^sha256:[0-9a-f]{64}$", "description": "SHA-256 of the canonical serialization of document; rejects truncated or transcoded payloads before validation" },
        "allow": {
          "type": "object", "additionalProperties": false,
          "description": "Closed object; omitted keys equal false; unknown members are validation failures",
          "properties": {
            "providerRestart": { "type": "boolean", "default": false, "description": "Admit deltas classified provider-restart" },
            "viewRebuild":     { "type": "boolean", "default": false, "description": "Admit deltas classified view-rebuild" }
          }
        }
      }
    },
    "result": {
      "type": "object",
      "title": "ConfigReloadResult",
      "required": ["generation", "outcome", "applied", "rejected", "diagnostics"],
      "additionalProperties": false,
      "properties": {
        "generation":  { "type": "integer", "minimum": 0, "maximum": 18446744073709551615, "description": "Application-local configuration generation; advances only on applied, unchanged on rejected" },
        "outcome":     { "enum": ["applied", "rejected"], "description": "A rejected delta is a completed operation, not a failed one" },
        "applied":     { "$ref": "#/$defs/changeReports" },
        "rejected":    { "$ref": "#/$defs/changeReports" },
        "diagnostics": { "type": "array", "maxItems": 256, "description": "Lint-shaped records of file 07, Schema 8.3" }
      }
    }
  },
  "$defs": {
    "changeReports": {
      "type": "array", "maxItems": 4096,
      "items": {
        "type": "object", "additionalProperties": false,
        "required": ["path", "action", "classification"],
        "properties": {
          "path":           { "type": "string", "maxLength": 1024, "description": "Canonical document dot-path" },
          "action":         { "type": "string" },
          "classification": { "enum": ["live-safe", "provider-restart", "view-rebuild", "restart-required"] },
          "detail":         { "type": "string", "maxLength": 256, "description": "Single-line, sanitized; never carries values derived from secrets" }
        }
      }
    }
  }
}
```

Skeleton invariants: the delta is computed and classified server-authoritatively by the instance against its own running configuration ([file 10, §11.3.2]); application is one writer-serialized transaction and the generation advances only after a successful commit; a rollback is a *failed* envelope result carrying `config.reload.failed` (Table 17.16), while a rejection is a *completed* result with `outcome: "rejected"`.

**Schema 17.6 — Protocol audit record `avui.audit/v1` as a JSON Schema skeleton (owned by [file 10, §11.7.3, Schema 11.2]; storage per [file 13, §14.4.4]; redaction policy per [file 14, §15.2.4]).**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://avui.dev/schemas/avui.audit/v1",
  "title": "AVUI protocol audit record",
  "type": "object",
  "required": ["recordId", "timestamp", "sequence", "sessionId", "adapter",
               "clientIdentity", "traceId", "event", "outcome", "redaction"],
  "properties": {
    "recordId":  { "type": "string" },
    "timestamp": { "type": "string", "format": "date-time", "description": "RFC 3339 wall clock, display only" },
    "sequence":  { "type": "integer", "minimum": 0, "description": "Per-session monotonic ordering domain" },
    "sessionId": { "type": "string", "description": "Agent session of file 10, Table 11.2; reserved value 'internal' for internal consumers" },
    "adapter":   { "enum": ["mcp", "ahp", "internal"] },
    "clientIdentity": { "type": "object",
      "required": ["name", "transport"],
      "properties": { "name": { "type": "string" }, "version": { "type": "string" },
                      "transport": { "type": "string" }, "origin": { "type": "string" } } },
    "traceId":   { "type": "string", "description": "Correlates envelope, approval, execution, transcript, and tool-call records end to end" },
    "correlation": { "type": "object",
      "properties": { "transcriptBlockId": { "type": "string" }, "toolCallId": { "type": "string" } } },
    "event":     { "type": "string", "description": "Closed set: session.*, capability.check, approval.*, operation.invoke, operation.result, data.export, input.inject, snapshot.capture, snapshot.restore, lifecycle.control, config.reload, replay.marker" },
    "operation": { "type": "string" },
    "target":    { "type": "string" },
    "capabilityCheck": { "type": "object",
      "properties": { "grant": { "type": "string" },
                      "result": { "enum": ["granted", "denied", "consent-required"] } } },
    "approvalRef": { "type": ["string", "null"] },
    "outcome":   { "type": "object",
      "properties": { "status": { "type": "string" }, "errorCode": { "type": ["string", "null"] } } },
    "redaction": { "type": "object", "required": ["applied"],
      "properties": { "applied": { "type": "boolean" }, "fields": { "type": "array", "items": { "type": "string" } },
                      "policy": { "type": "string" } } },
    "payloadDigest": { "type": "string", "description": "Commits to the pre-redaction payload (for example sha256:…) without storing it" }
  }
}
```

Record invariants (AVUI-CTL-023): every external-agent request, capability decision, approval, command invocation, data export, input injection, snapshot restore, lifecycle action, and configuration reload produces a record; redaction runs before the record is written; and retention eviction is itself recorded so gaps are never silent ([file 13]; AVUI-OBS-019).

**Schema 17.7 — Recording envelope `avui.record/v1` reference skeleton (owned by [file 13, §14.2.1]; protocol section per [file 10, §11.8.2], stored per [file 13, §14.2.2]; new per ADR-0003; the published JSON Schema artifact is `schemas/avui.record.v1.schema.json`).**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://avui.dev/schemas/avui.record/v1",
  "title": "AVUI application/protocol recording envelope",
  "type": "object",
  "required": ["header", "streams", "redaction", "truncation", "integrity"],
  "additionalProperties": false,
  "properties": {
    "$schema":        { "const": "avui.record/v1" },
    "header": {
      "type": "object", "additionalProperties": false,
      "required": ["implementation", "configuration_digest", "application", "clock"],
      "properties": {
        "implementation": { "type": "object", "required": ["name", "version"],
          "properties": { "name": { "type": "string" }, "version": { "type": "string" } } },
        "configuration_digest": { "type": "string", "pattern": "^sha256:[0-9a-f]{64}$",
          "description": "Digest of the redaction-normalized configuration; when reconstruction.kind is declarative it MUST equal sha256(canonical_json(reconstruction.document))" },
        "application": { "type": "object", "required": ["id", "version"],
          "properties": { "id": { "type": "string" }, "version": { "type": "string" } } },
        "clock": { "type": "object", "description": "Clock epoch metadata (kind, unit)" },
        "determinism": { "type": "object", "additionalProperties": false,
          "description": "Optional, additive: set only when the implementation can observe the consumption",
          "required": ["wall_clock_observed"],
          "properties": { "wall_clock_observed": { "type": "boolean" } } }
      }
    },
    "reconstruction": {
      "type": "object", "additionalProperties": false,
      "description": "Optional, additive (ADR-0003); omitted entirely by recordings that predate it — those decode and replay as stored-frame verification",
      "oneOf": [
        { "properties": { "kind": { "const": "none" } },
          "required": ["kind"], "additionalProperties": false },
        { "properties": {
            "kind":       { "const": "declarative" },
            "schema":     { "type": "string", "description": "Embedded document schema id; for 1.0 always avui.app/v1" },
            "redacted":   { "type": "boolean", "description": "True when the redaction filter altered the document" },
            "persistence_seed_applied": { "type": "boolean", "description": "True when a snapshot seed was loaded before the first recorded frame; replay never loads snapshots" },
            "document":   { "type": "object", "description": "Exact canonical JSON serialization of the normalized avui.app/v1 document as the loader produced it at record time, after the redaction filter" } },
          "required": ["kind", "schema", "redacted", "persistence_seed_applied", "document"],
          "additionalProperties": false } ]
    },
    "streams": {
      "type": "object", "additionalProperties": false,
      "required": ["inputs", "providers", "capabilities", "clock", "display"],
      "properties": {
        "inputs":       { "type": "array", "items": { "type": "object" }, "description": "Normalized file 04 events with sequence positions" },
        "providers":    { "type": "array", "items": { "type": "object" }, "description": "Provider output envelopes of file 06 as delivered to bindings" },
        "capabilities": { "type": "array", "items": { "type": "object" }, "description": "Resolved capability set and implementation capability profile (file 10, Schema 11.3)" },
        "clock":        { "type": "array", "items": { "type": "integer" }, "description": "Virtual tick values delivered by the scheduler" },
        "display":      { "type": "array", "items": { "type": "object" }, "description": "Canonical avui.display/v1 display lists, one per frame" }
      }
    },
    "redaction":  { "type": "object", "required": ["applied"],
                    "properties": { "applied": { "type": "boolean" },
                                    "policy": { "type": "string" } } },
    "truncation": { "type": "object", "description": "Present when the size ceiling finalized the file: truncated marker and bounds" },
    "integrity":  { "type": "object", "required": ["algorithm", "digest"],
                    "properties": { "algorithm": { "const": "sha256" },
                                    "digest": { "type": "string", "description": "sha256: over the canonical bytes with integrity.digest zeroed; covers reconstruction automatically" } } }
  }
}
```

Skeleton invariants (AVUI-SER-021…024, AVUI-SER-029): the envelope is one canonical JSON document — UTF-8, sorted keys, no insignificant whitespace, finite numbers only — with no binary segment or framing in v1; every stream, including the embedded document, passes the shared redaction filter before write, so recordings contain no recoverable secrets; and readers reject unknown envelope members with a stable structured error (whole-file rejection), so the pre-update reader cannot silently half-consume a reconstructable recording. The `reconstruction` member, `header.determinism`, and the replay-metadata fields of ADR-0003 §7 (`mode`, `strategy`, `reconstructable`, `redacted`, `determinism_wall_clock_observed`; record metadata gains `reconstructable` and `redacted`) are additive and optional.

**Schema 17.8 — `avui.widget-state/v1` snapshot section (owned by [file 13, §14.1.1]; registration metadata per [file 05, §6.5]; new per ADR-0004).**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://avui.dev/schemas/avui.widget-state/v1",
  "title": "AVUI custom-widget persisted-state section",
  "description": "Carried as the `widget-state` section of the avui.snapshot/v1 envelope (Schema 17.2); the envelope sections map is open, so no envelope-schema change was required. Version scope: this section's own integer version is the envelope spelling version (starts at 1) and is governed by AVUI-SER-006; AVUI-WID-033 governs each entry's payload version inside it (ADR-0004).",
  "type": "object",
  "required": ["schema", "version", "fields"],
  "additionalProperties": false,
  "properties": {
    "schema": { "const": "avui.widget-state/v1" },
    "version": { "type": "integer", "minimum": 1 },
    "fields": {
      "type": "object",
      "description": "One entry per widget instance, keyed by the resolved stable ID, emitted in ascending stable-ID order; at most 4,096 entries; covered by the envelope integrity.digest (no separate per-widget digest).",
      "maxProperties": 4096,
      "additionalProperties": false,
      "patternProperties": {
        "^.{1,256}$": {
          "type": "object",
          "required": ["type", "state_version", "state"],
          "additionalProperties": false,
          "properties": {
            "type": {
              "description": "Registered external name from the widget registry (reverse-domain form for third parties, e.g. com.acme.sparkline); never an implementation class or module path (AVUI-PLG-003).",
              "$ref": "#/$defs/text"
            },
            "state_version": {
              "description": "Widget registration's state_version at capture time (uint32 domain). Version 0 never appears in a written snapshot (a registration whose state_version is 0 declares no persisted state); the per-widget state schema id is derived, not stored: avui.widget-state/<registered-name>/v<state_version>.",
              "type": "integer", "minimum": 1, "maximum": 4294967295
            },
            "state": {
              "description": "Finite canonical-JSON object: no callables, no NaN/Infinity, nesting depth <= 32, per-entry byte ceiling persistence.max_widget_state_bytes (default 65536, minimum 1024).",
              "type": "object"
            }
          }
        }
      }
    }
  },
  "$defs": {
    "text": { "type": "string", "minLength": 1, "maxLength": 256,
              "pattern": "^[^\\u0000]+$" }
  }
}
```

Entry invariants: a widget whose registration declares no persisted fields produces no entry (no empty envelopes); the section appears only when the application opts in with `persistence.widget_state: capture` ([file 13, §14.1.1]); per-entry failures default only the affected widget, and only envelope-level conditions skip the whole section.

**MCP tool/resource/prompt mapping.** The MCP adapter publishes exactly three surfaces, each a projection of the control plane ([file 10, Table 11.1]; AVUI-MCP-001…004): resources are read-only context produced by `get`/`inspect`/`watch` envelopes under `tree.read`/`state.read` grants; tools are author-exposed commands translating to `command.invoke`, `property.set`, or other catalog envelopes, with input schemas derived from the command's typed argument declaration and results in MCP structured content plus a human-readable text fallback; prompts are parameterized operator workflows whose expansion yields content only. Discovery (`server/discover`, then exposure-filtered `tools/list`, `resources/list`, `prompts/list`) reflects author exposure, never the session's grant set (AVUI-MCP-006). Illustrative message exchange (owned semantics per [file 10, §11.4.2, §11.7.2]):

```json
// → client request: discover
{ "jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {} }
// ← adapter response
{ "jsonrpc": "2.0", "id": 1, "result": {
    "server": { "name": "hybrid-ops", "implementation": "AVUI/C++", "version": "1.0.0" },
    "protocolVersions": ["2026-07-28"],
    "capabilities": { "tools": true, "resources": true, "prompts": true } } }
// → client request: invoke an exposed tool lacking its grant
{ "jsonrpc": "2.0", "id": 2, "method": "tools/call",
  "params": { "name": "entry.append",
              "arguments": { "text": "…", "target": "avui://app/notes/model/entries" } } }
// ← structured error while the approval overlay is presented (consent routing)
{ "jsonrpc": "2.0", "id": 2, "error": { "code": -32000,
    "message": "consent.required",
    "data": { "code": "consent.required", "retryable": false, "traceId": "trc_77aa01…" } } }
```

The mapping preserves `code` and `retryable` without loss (AVUI-MCP-007); S2/S3 tools declare the corresponding MCP annotations as presentation hints that never lower policy (AVUI-MCP-008); and per-request protocol metadata replaces any session-handshake reliance (AVUI-MCP-005, AVUI-MCP-012).

**AHP channel/snapshot/action examples.** In embedded-host mode the host owns authoritative, immutable channel state organized as URI-addressed channels; a joining client receives a snapshot at a declared sequence followed by an ordered action stream; all updates flow through pure reducers; and client-mode changes are write-ahead optimistic actions with origin reconciliation (AVUI-AHP-001…005). Illustrative frames over a local message port (semantics per [file 10, §11.5]):

```json
// ← host: snapshot catch-up for channel ahp://session/s1/channel/transcript
{ "jsonrpc": "2.0", "method": "ahp/channelSnapshot", "params": {
    "channel": "ahp://session/s1/channel/transcript", "sequence": 131,
    "state": { "blocks": [ { "id": "blk_0187", "role": "assistant", "status": "complete" } ] } } }
// ← host: ordered action envelope (host-assigned sequence, origin-tagged)
{ "jsonrpc": "2.0", "method": "ahp/action", "params": {
    "channel": "ahp://session/s1/channel/transcript", "sequence": 132,
    "action": { "type": "transcript.append", "block": { "id": "blk_0188", "role": "user" } },
    "origin": { "clientId": "C", "ordinal": 9, "base": 131 } } }
// ← host: stale-action rejection with current head (client rolls back the provisional effect)
{ "jsonrpc": "2.0", "id": 41, "error": { "code": -32001, "message": "action.stale",
    "data": { "code": "action.stale", "retryable": true, "head": 131,
              "origin": { "clientId": "C", "ordinal": 10, "base": 128 } } } }
```

The full reconnect cycle — snapshot catch-up at 131, rebase of `C#9`/`C#10` to base 131, acceptance of `C#9` as 132, stale rejection of `C#10`, rollback by re-reducing from the snapshot — is the normative worked example of [file 10, §11.5.3] (AVUI-AHP-010, AVUI-AHP-011).

**Table 17.16 — Error code catalog (error model owned by [file 14, §15.1]; control-plane set owned by [file 10, §11.3.2]; parity-checked per AVUI-TEST-035)**

| Code | Category (Table 15.1 scope or ABI category) | Retryable | Meaning | Owner |
|---|---|---|---|---|
| `address.unresolvable` | protocol | no | Target `avui://` address expired or unresolvable; carries the failing address and class | [file 10, §11.3.1] |
| `capability.denied` | capability | no | Dispatch-time grant check failed; the denial itself is audited | [file 10, §11.7.1] |
| `consent.required` | capability | no | Operation parked pending the approval overlay; carries the trace ID | [file 10, §11.7.2] |
| `consent.denied` | capability | no | Operator, policy, or timeout denied the approval request | [file 10, §11.7.2] |
| `session.not-active` | protocol | yes (after resume/reconnect) | Envelope arrived while the session was not `ACTIVE` (Table 17.11) | [file 10, §11.2.2] |
| `operation.timeout` | protocol | per operation catalog | Operation exceeded its (clamped) timeout bound | [file 10, Table 11.5] |
| `operation.cancelled` | protocol | no | Cooperative cancellation via the envelope's cancellation token | [file 10, Table 11.5] |
| `validation.failed` | property / config | yes (after correction) | Argument or configuration validation rejected the change; carries source location | [file 10, §11.3.2]; [file 07, §8.5.1] |
| `envelope.unsupported-version` | protocol | no | Unknown envelope major version; names the supported set | [file 10, §11.3.1] |
| `config.reload.failed` | config | yes (after correction) | The validated delta failed during application and was rolled back; instance state unchanged; carries the first failing path and lifecycle state | [file 10, §11.3.2] (ADR-0002) |
| `action.stale` | protocol | yes (rebase and resubmit) | AHP action rejected: base sequence or preconditions invalidated; carries the current head | [file 10, §11.5.3] |
| `terminal.already_acquired` | runtime | no | Second `TerminalSession` acquisition on a terminal with an active session | [file 11, §12.2.2]; AVUI-CPP-019 |
| `host.lost` | io | no (session-terminal) | `avui-host` crashed or violated the protocol; delivered on all outstanding operations | [file 11, §12.3.3]; AVUI-ABI-016 |
| `AVUI-E-LOOP-ACTIVE` | runtime | yes (use the native async form) | `Application.run()` called while an event loop is running in the thread; remediation names `run_until_stopped()` | [file 12, §13.2.2]; AVUI-PY-015 |
| `AVP-PROVIDER-TIMEOUT` | provider | yes | Representative provider-scope error: sample acquisition exceeded the provider timeout; last-good retained | [file 14, Schema 15.1] (illustrative instance) |
| `AVL-*` lint family (for example `AVL-HOTKEY-DUPLICATE`, `AVL-SECRET-INLINE`) | config | yes (after correction) | Semantic warnings from the closed `avui.lints/v1` catalog; `error-leaning` severities fail under `--strict` | [file 07, §8.5.3, Schema 8.3]; AVUI-CFG-031 |

All error objects share the structured shape `{ code, category, retryable, message, context? }` — the same fields as the C ABI error object ([RAT §7]) and the Python exception hierarchy (AVUI-PY-007) — and every displayed or logged field is sanitized: secrets redacted, control characters and OSC content removed or escaped, summaries bounded to one line (AVUI-REL-007, AVUI-REL-008).

#### 17.4.2 C++ and Python API sketches

Both sketches are orientation extracts, not the normative surface: the C++ contract is owned by [file 11] and the Python contract by [file 12]; the parity obligations of D-34 are realized as AVUI-API-005 (identical semantics, idiom-following names).

**C++ sketch** — build targets per [file 11, Table 12.1] (`avui_core`, `avui_render`, `avui_terminal`, `avui_config`, `avui_cli`, `avui_c`, plus optional `avui_mcp`/`avui_ahp`); embedding per [file 11, §12.2]; concurrency entry points `run_loop`, `post_to_ui`, `spawn_worker` per [file 03, §4.2.2, §4.2.4]; C ABI per [file 11, §12.3.1].

```cpp
// Host-owned main; library loading and Runtime construction are side-effect-free (AVUI-CPP-016/017)
int main(int argc, char** argv) {
    host_log_init();
    avui::RuntimeOptions opts;
    opts.log_sink = &host_log;                  // diagnostics to the host sink
    avui::Runtime rt(opts);                     // no terminal, locale, signal, or stdio interaction
    try {
        avui::TerminalSession term(rt, avui::TerminalOptions::detect());
        // move-only RAII; release() idempotent; destructor restores on every path (AVUI-CPP-018)
        auto app = avui::load_file(rt, "dashboard.yaml", avui::TrustProfile::restricted());
        rt.post_to_ui([]{ /* safe hand-off onto the runtime queue */ });
        int code = rt.run_loop();               // single writer; returns via the quit paths
        term.release();
        return code;
    } catch (const avui::Error& e) {            // structured: code, category, retryable, context_json
        host_log(avui::LogLevel::error, "avui", e.what(), e.context_json());
        return 2;
    }
}
```

```c
/* Stable C ABI signatures (skeleton per file 11, Schema 12.1): opaque handles,
 * paired NULL-safe destroy functions, UTF-8 buffers with lengths, size-versioned
 * structs, structured errors, no C++ exceptions across the boundary. */
uint32_t    avui_abi_version(void);   /* major<<16 | minor; additive within major (AVUI-ABI-009) */
avui_status avui_runtime_create(const avui_runtime_options_t* opts,
                                avui_runtime_h* out, avui_error_t* err);
void        avui_runtime_destroy(avui_runtime_h rt);
avui_status avui_terminal_acquire(avui_runtime_h rt,
                                  const avui_terminal_options_t* opts,
                                  avui_session_h* out, avui_error_t* err);
void        avui_session_release(avui_session_h s);
avui_status avui_on_event(avui_app_h app, const char* pattern, size_t pattern_len,
                          avui_event_fn fn, void* user_data, avui_error_t* err);
```

**Python sketch** — curated surface per [file 12, Table 13.1]; asyncio-native runtime with bounded executors per [file 12, §13.2.1]; safe sync wrapper per [file 12, §13.2.2]; provider and binding declarations per [file 06, §7.6.2].

```python
from avui import Application
from avui.layout import Vertical
from avui.widgets import Label, Table
from avui.data.providers import CallableProvider


def build_app() -> Application:
    # Explicit construction; side-effect-free before run (AVUI-PY-006)
    app = Application(id="host-metrics", title="Host Metrics")
    app.set_root(Vertical(Label("Host Metrics"), Table(id="metrics-table")))

    async def read_vmstat() -> list[dict[str, object]]:
        # argv form only; shell off by default — sampled on the bounded thread executor
        return await app.workers.run_blocking(sample_vmstat)

    # CallableProvider declaration; scheduling fields in seconds (file 06, Table 7.9)
    app.providers.add("host-metrics",
                      CallableProvider(read_vmstat, interval=2.0, stale_after=5.0))
    # Binding declaration; schema defaults fill the remaining fields (file 06, Schema 7.2)
    app.bind(source="provider:host-metrics.records", target="widget:metrics-table.rows",
             merge="upsert", on_error="keep-last-good")
    return app

async def amain() -> int:
    app = build_app()
    async with app:                               # startup ordering of file 03, §4.3.3
        return await app.run_until_stopped()      # native asyncio form: app drives the host loop

def main() -> int:
    return build_app().run()   # sync wrapper: valid only with no running loop in the thread;
                               # otherwise raises LifecycleError("AVUI-E-LOOP-ACTIVE") (AVUI-PY-015)
```

Sketch-to-contract notes: the C++ `run_loop()` and the Python event loop realize the same single-writer runtime queue ([file 03, §4.4.1]; AVUI-PY-011); `post_to_ui`/`call_in_loop` and `run_blocking`/`run_cpu` are the bounded foreign-thread and executor adapters (AVUI-PY-012…014); construction is side-effect-free in both languages (AVUI-CPP-017, AVUI-PY-006); and both surfaces raise the structured error shape of Table 17.16 (AVUI-CPP-019, AVUI-PY-007).

### 17.5 Glossary and Checklists

#### 17.5.1 Glossary of canonical terms and aliases

The canonical vocabulary is owned by [file 02, §3.1] (AVUI-DOM-001): every normative statement, public API, schema key, and diagnostic across files 00–16 uses these names and no other. Table 17.17 consolidates the seventeen canonical terms with one-line responsibilities; Table 17.18 republishes the compatibility aliases (documentation and migration only, AVUI-DOM-002); Table 17.19 expands the abbreviations used throughout the set.

**Table 17.17 — Canonical terms (owned by [file 02, Table 3.1])**

| Term | One-line responsibility |
|---|---|
| Application | Top-level owner of backend, view roots, overlay stack, runtime queue, FocusManager, command router, providers, bindings, theme resolver, diagnostics, and cancellation scope; constructed without touching the terminal; no singleton. |
| View | Logical top-level page with its own focus history and scroll/selection state; at most one active per presentation scope; lifecycle per §17.1. |
| Overlay | Layered subtree composed above view content (dialogs, menus, tooltips, notifications) with modality, placement, dismissal, and z-order policy. |
| Widget | Base node of the retained UI tree: identity, lifecycle hooks, reactive properties, styles, handlers, layout participation, deterministic bounded paint, semantic metadata. |
| Container | Widget whose primary responsibility is child ownership and layout policy (stack, dock, scroll, flex, grid, tabs, split). |
| Provider | Lifecycle-managed producer of data or events, independent of rendering, with the eight-state machine and freshness semantics of §17.1. |
| Model | Observable, serializable value container consumed through bindings (scalar/object, keyed list, selection, tree, table, bounded stream). |
| Binding | Declared mapping between a model or provider sample and a widget property, with direction, transforms, null/error policies, and coalescing. |
| Command | Semantic namespaced action with typed arguments, queryable enablement, and sync/async handler; the convergence point of all activation paths. |
| Backend | Adapter converting normalized framework operations into terminal-specific initialization, input decoding, cell output, cursor control, and capability discovery. |
| Canvas | Backend-neutral two-dimensional grid of cells produced by painting; the only surface widgets paint through. |
| Cell | Atomic rendered unit: one display column carrying a grapheme cluster or continuation marker, width in {0, 1, 2}, resolved style, optional metadata. |
| DisplayList | Serializable, backend-neutral description of one committed frame; the primary golden-test artifact. |
| DamageSet | Bounded set of screen rectangles requiring repaint in the next frame, in post-clipping screen coordinates. |
| FocusManager | Centralized owner of focus state per scope, eligibility, traversal, relocation, and the effective terminal cursor. |
| Theme | Reusable, versioned set of semantic style tokens and rules resolved through the documented cascade. |
| Registry | Typed registry of named factories (the nine kinds of [file 13, §14.3.1]: widgets, providers, commands/actions, transforms, themes, backends, serializers, config extensions, and dev tools) with version, schema, capabilities, and origin. |

**Table 17.18 — Compatibility aliases, documentation and migration only (owned by [file 02, Table 3.3])**

| Legacy term | Canonical equivalent | Context rule |
|---|---|---|
| Screen | View | Direct alias; legacy drafts avoided collision with `curses.window`. |
| Window (full-screen) | View | Maps to a View or framed root Container. |
| Window (floating/panel) | Overlay or positioned framed Container | Decided by whether the surface lived in the overlay layer or the layout tree. |
| Component | Widget | Direct alias; the legacy measure/arrange/paint/handlers contract carries over. |
| DataSource / Source | Provider | Direct alias; `CommandDataSource` maps to the process (command) provider kind. |
| Render arbiter | UI runtime (single-writer context) | Same concept; "arbiter" retained only in process-isolation discussion. |

**Table 17.19 — Abbreviations**

| Abbreviation | Expansion | First defined |
|---|---|---|
| ABI | Application Binary Interface | [file 11, §12.3] |
| ADR | Architecture Decision Record | [file 00, §1.2.3] |
| AHP | Agent Host Protocol (Microsoft; baseline 0.8.0) | [RAT §3]; [file 10, §11.5] |
| CSI / OSC / SGR | ANSI escape-sequence families: Control Sequence Introducer / Operating System Command / Select Graphic Rendition | [file 04, §5.3.4, §5.6.5] |
| FSM | Finite-state machine | §17.1 |
| JSON-RPC | JSON Remote Procedure Call 2.0 wire format | [file 10, §11.4.2] |
| MCP | Model Context Protocol (baseline 2026-07-28) | [RAT §3]; [file 10, §11.4] |
| RAII | Resource Acquisition Is Initialization | [file 11, §12.2.2] |
| RFC | Request for Comments (IETF); RFC 2119/8174 govern normative keywords | [file 00, §1.1.1] |
| SBOM | Software Bill of Materials | [file 14, §15.2.4] |
| SemVer | Semantic Versioning | [file 00, §1.3.2] |
| UTF-8 / UAX #29 | Unicode Transformation Format, 8-bit / Unicode text-segmentation annex (grapheme clusters) | [file 02, §3.2.3]; [file 04, §5.3.1] |
| VT | Virtual Terminal (ANSI/VT escape protocol family) | [file 04, §5.1.4] |
| XDG | X Desktop Group base-directory specification (Linux state/config locations) | [RAT §8]; [file 13, §14.1.2] |

#### 17.5.2 Release qualification, security review, and conformance parity checklists

The three checklists below operationalize existing requirements for gate reviews; each item cites the canonical ID whose row carries the normative obligation, and no item adds an obligation of its own. A `core-1.0` or `staged-1.0` row failing an applicable item blocks the release (AVUI-TEST-026). The checklists serve three distinct gates. The release qualification checklist (Table 17.20) is executed per release candidate and mirrors the definition-of-done matrix of [file 15, Table 16.4]: it asks whether evidence exists and agrees across implementation, verification, and documentation for every requirement class. The security review checklist (Table 17.21) is executed per release cycle and whenever a security-relevant baseline changes — a new protocol revision, a new provider kind, a new plugin discovery path — walking the four untrusted boundaries of [file 14, §15.2] (declarative documents, untrusted text, executed commands, external agents) plus the audit and supply-chain surfaces. The conformance parity checklist (Table 17.22) is the human-readable form of the AC-20 parity gate: most of its items are mechanically enforced by the parity corpus, and the checklist exists so reviewers can confirm that the corpus itself covers each shared artifact of C-01 rather than trusting the suite's own green status. Items are phrased as verifiable questions of fact ("is X true of this build?"), each answerable by a named verification artifact: a scenario result record, a conformance-suite pass set, a capability-profile diff, or an audit document. Where an item fails, the cited requirement ID routes the finding to the owning chapter and to the traceability matrix row whose verification artifact is missing or red.

**Table 17.20 — Release qualification checklist (items derive from [file 15, §16.1–16.3] and [file 00, §1.3])**

| # | Check | Requirement reference(s) |
|---|---|---|
| R1 | Every `core-1.0`/`staged-1.0` requirement has implementation evidence in both realizations (or a declared capability-profile absence), passing verification evidence, and current documentation, per the definition-of-done matrix. | AVUI-TEST-026 |
| R2 | Every `optional-capability` requirement is verified in each enabling build/profile, with unimplemented options listed in the capability profile. | AVUI-TEST-027 |
| R3 | No `deferred` requirement carries a partial implementation without an ADR; deferred boundaries re-confirmed at the phase gate. | AVUI-TEST-028 |
| R4 | The full acceptance catalog runs green, headless and unattended, for both implementations, with JSON result records filed against requirement IDs in the traceability matrix. | AVUI-TEST-029, AVUI-TEST-032 |
| R5 | The exit-path matrix (AC-01) shows complete terminal restoration on every path, diagnostics after restoration, and no leaked children. | AVUI-TEST-030, AVUI-REL-011, AVUI-REL-012 |
| R6 | Golden display lists (AC-02) are byte-stable across runs and implementations within each declared capability profile. | AVUI-TEST-031 |
| R7 | No nondeterministically failing scenario is unquarantined or silently retried to green. | AVUI-TEST-034 |
| R8 | Performance gates ran as AC-18 in recorded reference environments, p50/p95 published with environment IDs and commit; no provisional baseline is presented as a gate. | AVUI-TEST-038, AVUI-TEST-039, AVUI-TEST-040 |
| R9 | Graceful shutdown completes within the ceiling after cancellation grace on both implementations. | AVUI-REL-015 |
| R10 | The ratified CLI command set is present in both realizations with stable exit codes and `--format json` surfaces validating against published schemas. | AVUI-CLI-001, AVUI-CLI-003, AVUI-CLI-007 |
| R11 | Traceability-matrix audit passes: no orphan requirements, five-field rows, registered verification phrases, applicability values from the closed set. | AVUI-DOC-003, AVUI-DOC-004, AVUI-DOC-005, AVUI-DOC-011 |
| R12 | Document-control blocks are current in all 17 master files; the consolidated Markdown and DOCX regenerate cleanly from the master set. | AVUI-DOC-007, AVUI-DOC-008 |
| R13 | Released artifacts carry SBOMs; registry and plugin metadata carry origin and version. | AVUI-SEC-020 |
| R14 | Project naming is "AVUI" throughout; package naming follows D-35 (ADR-0005), with availability re-verified immediately before first publication per the ADR-0005 §5 fallback rule (AVUI-DOC-009, AVUI-MAINT-028). | AVUI-DOC-009 |

**Table 17.21 — Security review checklist (items derive from [file 14, §15.2], [file 07, §8.4], and [file 10, §11.7])**

| # | Check | Requirement reference(s) |
|---|---|---|
| S1 | Declarative documents are data-only in every profile: no `eval`/`exec`, no serialized callables, no arbitrary imports from document names, safe parsers only; violations are validation errors. | AVUI-SEC-001 |
| S2 | Shell execution is off by default; `shell: true` marks the executable artifact, warns at startup, and is rejected under restricted stance and `--no-shell`. | AVUI-SEC-002, AVUI-CFG-002, AVUI-CLI-009 |
| S3 | Hostile-text corpus passes: ANSI stripped by default, OSC always stripped, no data-driven terminal-title changes, on both backends and in errors, logs, and the inspector. | AVUI-SEC-003, AVUI-REL-008 |
| S4 | Every input-driven allocation, queue, buffer, retry, and grammar has a declared bound with visible drop accounting; flood corpus shows no unbounded growth. | AVUI-SEC-004 |
| S5 | Path policy holds: normalization and validation, bounded includes with cycle detection and network disabled, state files at 0600 and directories at 0700. | AVUI-SEC-005 |
| S6 | Secret-injection sweep across all sinks (logs, snapshots, errors, inspector, audit, crash reports) finds only redacted wrappers or `${secret:…}` references; reveals occur solely as scoped, audited, trusted-prompt operations and are never persisted. | AVUI-SEC-006, AVUI-SEC-018, AVUI-SEC-019 |
| S7 | Plugin discovery is allowlisted with hardened-mode auto-discovery off; handler references resolve only within declared plugin paths. | AVUI-SEC-007 |
| S8 | No pickle or native-object deserialization of untrusted data anywhere, including IPC envelopes, snapshots, and recordings. | AVUI-SEC-008 |
| S9 | The documented non-protections (no built-in command sandboxing; trusted configs equivalent to scripts) appear in the user security documentation. | AVUI-SEC-009 |
| S10 | Trust-posture matrix verified stance by stance: undeclared capabilities denied, monotonicity holds, unknown files load inspect-only (tooling) / restricted (`run`), elevation is explicit and attributable with the executable-artifact display. | AVUI-SEC-010, AVUI-SEC-011, AVUI-SEC-012, AVUI-CFG-026 |
| S11 | One policy engine returns granted/denied/consent-required for all initiators; prompts show capability, requester, redacted arguments, consequences; timeout defaults to deny; every verdict is audited; remembered decisions are persisted, revocable, and stance-bounded. | AVUI-SEC-014, AVUI-SEC-015, AVUI-SEC-016 |
| S12 | Sandbox-hook declarations are validated integration points; a hook that fails to start blocks the command rather than running unwrapped. | AVUI-SEC-017 |
| S13 | Audit log is append-only, digest-chained, pre-redacted, bounded with recorded eviction, and reachable headlessly. | AVUI-SEC-021, AVUI-OBS-019 |
| S14 | External-agent posture is deny-by-default with the inspect-only baseline; the fourteen grants are separate and revocable; consent routing auto-denies stance-forbidden requests; no agent-supplied metadata lowers policy. | AVUI-CTL-021, AVUI-CTL-022, AVUI-SEC-024 |
| S15 | Remote transports require authentication, per-grant authorization, TLS where applicable, origin display, and disconnect cleanup; default local deployments open no network listeners. | AVUI-CTL-020, AVUI-SEC-013 |
| S16 | The MCP/AHP threat model (T1–T5) was reviewed this release cycle and updated for any protocol-baseline change. | AVUI-SEC-023, AVUI-SEC-025 |
| S17 | Dependency registry entries carry purpose, ownership, version range, license review, and security-update policy. | AVUI-SEC-022 |

**Table 17.22 — C++/Python conformance parity checklist (items derive from [file 15, §16.2.2] and the parity rows of files 10–12)**

| # | Check | Requirement reference(s) |
|---|---|---|
| P1 | The parity gate passes: both implementations pass the shared conformance corpus with identical pass sets as AC-20 on this release candidate. | AVUI-TEST-035, AVUI-TEST-037 |
| P2 | Every declared difference exists only as a capability-profile entry naming affected requirement IDs, a cause class, and a remediation horizon; no undocumented divergence exists. | AVUI-TEST-036 |
| P3 | Golden display lists are shared corpus artifacts and byte-stable across implementations within each capability profile. | AVUI-TEST-031 |
| P4 | Event records (`avui.event/v1`) and event/command names match across implementations in the parity suite. | AVUI-EVT-001 |
| P5 | Configuration validation diagnostics — codes, severities, locations, pipeline stages — match between the C++ and Python loaders on the diagnostic corpus. | AVUI-CFG-027, AVUI-CPP-005 |
| P6 | Snapshot serialization validates against `avui.snapshot/v1` identically in both implementations (JSON only, integrity digest, migration chains). | AVUI-SER-001, AVUI-SER-005, AVUI-SER-006 |
| P7 | Control-plane schemas, operation catalog metadata, grant IDs, and the error taxonomy are shared verbatim; MCP and AHP adapters pass the same protocol conformance suites in both languages. | AVUI-CTL-011, AVUI-MCP-015, AVUI-AHP-015 |
| P8 | Public API semantics for parity-participating surfaces (runtime, widgets, providers, commands, config) are identical, with naming allowed to follow language idiom. | AVUI-API-005 |
| P9 | Unicode behavior matches: the C++ Unicode implementation (ICU or reviewed bundled tables with declared version and provenance) passes the shared Unicode corpus with results identical to Python. | AVUI-CPP-015 |
| P10 | The pure-Python install passes the full conformance corpus with no C++ artifacts, confirming "pure Python" as a supported, non-degraded configuration. | AVUI-PY-010 |
| P11 | Static and shared C++ artifacts are behaviorally identical across the conformance corpus; the C ABI surface is frozen for the major version with additive-only changes. | AVUI-CPP-009, AVUI-ABI-009 |
| P12 | Structured error objects carry the same code/category/retryable/context fields in both languages and across the C ABI. | AVUI-PY-007, AVUI-ABI-007 |

### 17.6 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Initial draft of chapter 17 per outline §17 and the appendix rule of [file 00, §1.1.4]: state-machine compendium republishing the application, view (both realizations), provider, modal focus-trapping, approval-overlay, and agent-session FSMs with guards (§17.1); language-neutral event, command, and default-keymap references as N-02 shared artifacts including the agent/REPL cancellation chords (§17.2); four worked configuration examples in dual YAML/JSON serialization and the four reference schema skeletons `avui.app/v1`, `avui.snapshot/v1`, `avui.capability/v1`, `avui.selection/v1` (§17.3); operation-envelope and audit-record JSON Schema skeletons, MCP/AHP message examples, the error code catalog, and the C++/Python API sketches (§17.4); consolidated glossary and the release-qualification, security-review, and conformance-parity checklists with per-item requirement references (§17.5). No canonical requirement IDs allocated; all identifiers are cross-references to rows owned by files 00–15. | none (appendix; republished artifacts only) | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass (editorial, chapter review findings): the shared registry members previously introduced only here are now owned by their chapters and cited as cross-references — `action.stale` by [file 10, §11.3.2, §11.5.3]; `app.diagnostics_dump` and `view.previous` by [file 04, §5.6.2, §5.6.6, §5.6.7]; `approval.allow`, `approval.deny`, `approval.cycle_scope`, `approval.toggle_details` by [file 09, §10.3.1]; and the concrete `list.cursor_*`/`view.scroll_*` members by [file 05, §6.2.4, §6.2.6]. Keymap precedence citation corrected from [file 04, §5.6.6] to [file 04, §5.6.8, Table 5.10] (§5.6.6 retained for routing); chord spelling harmonized with the owning chapters (file-04-owned bindings use `Ctrl-Q`/`Ctrl-\`/`Ctrl-Tab`/`Ctrl-Shift-Tab`/`Shift-Tab`; file-09-owned agent/REPL chords keep `Ctrl+C`/`Ctrl+Q`/`Ctrl+\`); C++ sketch error field corrected from `retrySafe` to `retryable` per [file 11, Schema 12.1]; Python sketch rewritten to the evidenced API style of [file 12, §13.2.2] (explicit `Application(id=…)`, `CallableProvider`, `app.bind(…)` calls; unevidenced subclass/decorator style removed); modal focus-trapping FSM split into a state table (Table 17.7) plus a guarded transition table (Table 17.8) for outline uniformity, with subsequent tables renumbered 17.8–17.21 → 17.9–17.22 and internal references updated. No canonical requirement IDs allocated; no normative content added. | none (appendix; republished artifacts only) | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation made all four dual-serialization examples validate against the shared loader: timer and stream providers now carry their required freshness policies; file providers use the owned `mode`, `interval`, and `stale_after` fields; the kiosk model/widget use the canonical `keyed-list` and `list-view` registered names; and MCP/AHP endpoint examples use the protocol-specific transport/channel schema. The event appendix also republishes the four TreeView event types already owned by [file 05]. No canonical requirement row changed. | none (appendix; republished artifacts only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation corrected the agent/REPL worked pair to the profile-owned persistence contract: sensitive choices use the `agent-transcript`/`agent-composer` switches, model selection uses `settings.agent_model`, and session/layout/model/viewport fields are no longer duplicated under generic `persistence.fields`. The YAML/JSON pair remains executable and identical after parsing. | none (appendix; republished artifacts only) | implementation reconciliation / pending review |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
