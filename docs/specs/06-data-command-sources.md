## 7. Data Sources, Command Integration, Models, and Bindings

**Document control:** version `1.0.0-draft.1`; status: draft; master file `06-data-command-sources.md` of the 17-file Markdown master set; depends on files 02 (object model, addressing, state dimensions), 03 (runtime queue, scopes, scheduling), 04 (event taxonomy, ANSI handling), and 05 (data-widget presentation states); feeds files 07 (declarative provider/binding syntax), 09 (agent streaming), 10 (control-plane operations on providers and models), 13 (provider health observability), 14 (security limits), and 15 (conformance).

- **Last change:** 2026-08-25 — revision pass 1 (see §7.7).
- **Change summary:** specified the Provider abstraction and pull/push contract; the provider lifecycle FSM (`CREATED`/`STARTING`/`READY`/`STALE`/`DEGRADED`/`FAILED`/`STOPPING`/`STOPPED`) with triggers, guards, events, and cleanup obligations; the sample envelope schema; the provider type matrix; command/process provider execution forms, process management, parameter binding, scheduling, overlap policies, and sandbox hooks; the parser matrix with total-parser and malformed-record behavior; merge semantics; bounded buffers, the end-to-end backpressure chain, and streaming primitives; model types, the binding declaration schema, safe transforms, binding diagnostics, freshness presentation; and the argv → JSONL → bounded table worked example. Revision pass 1: added binding-declared `merge`, `stale_after` override, and bounded `queue` to Schema 7.2/Table 7.19 (worked example aligned; widget-level `stale_after` removed); split update modes from queue overflow policies across Table 7.16, AVUI-DAT-028, and AVUI-DAT-032; added the `channel` core provider type so typed-channel feeds do not depend on the optional `stream-socket` provider; corrected the `proc` parser note (`UNAVAILABLE` is view-level, not a provider state); split upsert config-time validation from deterministic runtime duplicate handling; made §7.6.3 the owner of the restricted value-transform grammar, distinct from the [file 08] selector predicate core; moved AVUI-DAT-020 to `core-1.0` as an integration point; added the no-sample-yet freshness row to Table 7.20; framed lane-2 coalescing as cite-only ([file 03] owns it); corrected stale §7.6.x cross-references; repaired provenance (`SRC-C §1.2` for executable artifacts, `DS:CMP-021`/`SRC-B §3.5` for buffers, `SRC-B §6.2`/`§14` replacing unverifiable `D01:DAT-018/019`); and normalized all verification phrases to the [file 00, §1.3.1] registry.
- **Affected canonical requirement IDs:** AVUI-DAT-001…040, AVUI-CFG-001…002.
- **Reviewer / approver:** drafting stage / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter owns how an AVUI application obtains data: the Provider contract and lifecycle, command and process execution, parsing of untrusted output, bounded buffering and backpressure, and the Model and Binding layer that delivers values to widgets. Data acquisition is fully separated from rendering (retained item 108): providers never paint, never touch the Backend, and never call widget APIs off the runtime queue; widgets consume Models and presentation states, never provider internals. Mechanisms owned elsewhere are cited, not redefined: the runtime queue lanes, fairness bounds, scoped tasks, and monotonic-clock rules belong to [file 03, §4.4]; event records and the `provider.*` namespace belong to [file 04, §5.6.4]; ANSI/OSC rendering policy belongs to [file 04, §5.3.4]; widget presentation states belong to [file 05, §6.1.2]; declarative key spelling belongs to [file 07]; the trust-profile permission matrix and the security threat model belong to [file 14]; approval policy belongs to [file 09]. Requirement tables use the five-field row format of [file 00, §1.1.4]; the `AVUI-DAT-*` sequence and the `AVUI-CFG-001`/`AVUI-CFG-002` rows below are owned by this chapter, with the `AVUI-CFG` sequence continuing at `AVUI-CFG-003` in [file 07] [RAT §11].

### 7.1 Provider Abstraction and Lifecycle

#### 7.1.1 The provider contract

A Provider is a lifecycle-managed producer of typed values or record batches, as catalogued in [file 02, §3.1.1]; this chapter owns its contract (retained item 91) [SRC-A §20.2; SRC-B §6.1]. Every provider, built-in or plugin-registered, satisfies four obligations.

1. **Explicit lifecycle.** A provider is created from configuration or code, started, produces zero or more samples, and is stopped with bounded cleanup, per the FSM of §7.1.2. Providers are owned by the Application's provider manager and run inside a provider scope of [file 03, Table 4.8], so stopping a provider deterministically cancels its timers, in-flight runs, parser pipelines, and upstream subscriptions.
2. **Queue-mediated delivery.** Every sample a provider emits is posted to lane 2 (provider/data) of the central runtime queue ([file 03, Table 4.7]; AVUI-RUN-033) as an immutable envelope (§7.1.3). A provider callback arriving from a worker thread, executor, or child-process supervisor never assigns widget or model state directly (AVUI-STA-004); it posts.
3. **One acquisition, many consumers.** The provider manager runs each provider instance at most once per configured identity and fans its samples out to every binding that references it; duplicate acquisition occurs only when an application explicitly declares two provider instances [D01:DAT-022].
4. **No widget-owned acquisition.** Polling loops, timers, and blocking I/O belong to the provider runtime and the scheduler of [file 03, §4.4], never to widgets (retained item 108) [D01:DAT-005]. A widget that needs data declares a binding; it does not spawn threads.

The language-neutral contract distinguishes two acquisition modes and normalizes both into the same envelope stream [SRC-B §6.1]. A *pull* provider implements a poll operation returning one result batch — a records sequence, a `replace` flag selecting snapshot versus append semantics, an `ok` flag, an optional structured error, and a metadata map (exit code, duration, bytes read). A *push* provider implements subscribe semantics against a sink and delivers the same batch shape incrementally. One-shot providers are pull providers whose first successful poll completes them. Concrete providers may expose a simpler surface when only one mode applies; the provider manager normalizes lifecycle, envelope wrapping, and error classification regardless [SRC-A §20.2].

An illustrative Python sketch (the C++17+ equivalent, using explicit futures and scoped stop tokens, is specified in [file 11]; the asyncio-native realization in [file 12]):

```python
class Provider(Protocol[T]):
    id: str
    mode: Literal["pull", "push"]
    async def start(self, ctx: ProviderContext) -> None: ...
    async def stop(self) -> None: ...                 # bounded cleanup; scope-cancelled
    async def poll(self) -> ResultBatch[T]: ...       # pull providers
    def subscribe(self, sink: Sink[ResultBatch[T]]) -> Subscription: ...  # push providers
```

`ProviderContext` carries the injected clock, diagnostics sink, cancellation token, worker/executor handles, and capability grants of the provider scope; providers receive no other ambient authority. Provider instances are addressable as `avui://app/{app}/provider/{id}` per [file 02, §3.5], which is how the inspector, the control plane of [file 10], and binding diagnostics refer to them.

**Table 7.1 — Normative requirements: provider abstraction**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-001 | Data acquisition MUST be fully separated from rendering: providers MUST NOT paint, MUST NOT perform backend I/O, and MUST NOT mutate widget or model state off the runtime queue; every sample MUST reach UI state through the runtime queue's provider/data lane. | Specification review; Unit or property test (thread-identity assertion); Soak, fuzz, or failure-injection run (cross-thread posting stress) | core-1.0 | retained items 91, 108; D01:DAT-001, D01:DAT-003; [SRC-A §20.1] |
| AVUI-DAT-002 | Every provider MUST implement the explicit lifecycle of §7.1.2 (start/stop with bounded cleanup, plus pull-poll or push-subscribe acquisition normalized by the provider manager); polling MUST use the runtime scheduler, never widget-owned threads or unmanaged timer loops. | Unit or property test; Specification review | core-1.0 | retained items 91, 108; D01:DAT-002, D01:DAT-005; [SRC-B §6.1] |
| AVUI-DAT-003 | Providers MUST execute within a provider lifecycle scope of [file 03, Table 4.8]; stopping a provider MUST cancel its owned tasks, timers, subscriptions, and in-flight runs with the scope's bounded grace, and cancellation MUST be reported distinctly from failure. | Unit or property test (scope-teardown accounting) | core-1.0 | retained item 15; AVUI-RUN-035, AVUI-RUN-036; [SRC-A §21] |
| AVUI-DAT-004 | The provider manager MUST run one acquisition per provider instance and fan samples out to all referencing bindings; duplicate acquisition MUST occur only through an explicitly declared second provider instance. | Unit or property test (multi-binding fan-out with acquisition counting) | core-1.0 | D01:DAT-022; [SRC-A §20.9] |
| AVUI-DAT-005 | Provider task failures MUST be contained within the provider's error classification and MUST NOT crash or corrupt the backend output path, the event dispatcher, or the frame pipeline. | Soak, fuzz, or failure-injection run | core-1.0 | D01:DAT-023; [SRC-A §27.1] |

#### 7.1.2 FSM: provider lifecycle

Every provider instance is in exactly one of eight states at any time (retained item 92) [SRC-A §20.3, App. A.5]. The state machine is the freshness and diagnostics backbone of the data subsystem: bindings, presentation states ([file 05, §6.1.2]), the inspector, and the observability feed of [file 13] all derive from it. Table 7.2 defines the states; Table 7.3 fixes the legal transitions, their triggers and guards, the events emitted, and cleanup obligations.

**Table 7.2 — Provider lifecycle states**

| State | Meaning | Freshness consequence |
|---|---|---|
| `CREATED` | Configured and validated; no resources acquired. | No data; consumers see empty/loading presentation. |
| `STARTING` | Acquiring resources: spawning the first process, opening the file, connecting the socket, registering the timer. | Consumers see loading presentation. |
| `READY` | Operational; producing or able to produce valid samples within the freshness policy. | Fresh (`good`). |
| `STALE` | A last-good value exists, but no new good sample has arrived within the provider's `stale_after` window. | Stale: last-good data retained and marked. |
| `DEGRADED` | Operating with recoverable errors or partial data: retry/backoff in progress, malformed-record rate above the provider's declared threshold, or a reduced-fidelity path active. | Degraded indicator; last-good or partial data distinguishable. |
| `FAILED` | Currently unable to produce valid values: `max_failures` consecutive failures exhausted the retry budget. | Error placeholder plus accessible diagnostic; provider continues slow probing (self-healing) unless stopped. |
| `STOPPING` | Stop or scope cancellation requested; in-flight runs and resources being released. | Data frozen; presentation unchanged until disposal. |
| `STOPPED` | Released and inactive. Terminal-absorbing except for an explicit re-start. | No data flow; last-good retained only if the owning model keeps it. |

**Table 7.3 — Provider lifecycle transitions**

| Transition | Trigger | Guard | Emitted event / diagnostics | Cleanup obligations |
|---|---|---|---|---|
| `CREATED → STARTING` | `start` request from the provider manager (startup sequence of [file 03, §4.3.3], view revival, or explicit refresh) | Configuration validated; capabilities granted per [file 14] | `provider.state.changed` | Allocate within the provider scope; every acquired resource registered for release. |
| `STARTING → READY` | Resources acquired; scheduling or subscription active | none | `provider.state.changed` | — |
| `STARTING → FAILED` | Initialization error (spawn `ENOENT`, permission denied, connection refused) | Error classified as non-transient, or retry budget exhausted before first success | `provider.state.changed` with error digest | Partial acquisitions released in reverse order. |
| `READY → STALE` | Monotonic clock exceeds last-good sample time + `stale_after` | A last-good value exists | `provider.state.changed`; staleness age exposed to bindings | None; acquisition continues. |
| `STALE → READY` | New good sample | none | `provider.state.changed` | — |
| `READY → DEGRADED` | Recoverable failure (non-OK exit, timeout, parse errors beyond threshold) with last-good retained, or first retry entered | Error classified recoverable | `provider.state.changed`; error record (§7.3.2) stored | In-flight run terminated per §7.3.2 if still running. |
| `STALE → DEGRADED` | Recoverable failure while already stale | none | `provider.state.changed` | As above. |
| `DEGRADED → READY` | Good sample after recovery | none | `provider.state.changed` (recovery) | Retry/backoff state reset. |
| `DEGRADED → FAILED` | Consecutive failure count reaches `max_failures` | none | `provider.state.changed` with failure history digest | Retry/backoff state replaced by the slow-probe schedule of §7.3.4. |
| `FAILED → DEGRADED` | Probe attempt entered under the slow-probe schedule | Provider not stopped | `provider.state.changed` | — |
| `FAILED → READY` | Probe succeeds | none | `provider.state.changed` (recovery) | Failure counters and backoff reset. |
| any non-terminal → `STOPPING` | Stop request, scope cancellation, view-teardown policy, application shutdown | none | `provider.state.changed` | Cancel the provider scope: timers cancelled, in-flight process groups terminated with the §7.3.2 grace sequence, handles closed, queue posts from the provider's context rejected thereafter. |
| `STOPPING → STOPPED` | Scope teardown complete or grace expired | none | `provider.state.changed`; final counters (samples, dropped, malformed, failures) flushed to [file 13] | All resources released; forced teardown artifacts (abandoned executor work, killed process trees) accounted. |
| `STOPPED → STARTING` | Explicit re-start (refresh command, control-plane operation) | Provider still registered | `provider.state.changed`; restart counter incremented | Treated as a fresh acquisition cycle. |

Three rules bind the whole machine. First, `FAILED` is not absorbing: a provider that exhausts its retry budget downgrades to a slow probe interval rather than giving up permanently, because monitoring targets routinely recover on their own [SRC-B §6.2, DS:DATA-016]; permanent removal happens only through an explicit stop. Second, `STALE` and `DEGRADED` never discard last-good data on their own — disposal of last-good content is a model/binding error-policy decision (§7.6.4), not a lifecycle side effect. Third, every transition publishes `provider.state.changed` with the provider address, previous and current state, a reason code, and an error digest where applicable; the transition stream is bindable, so a status field can reflect provider health through an ordinary binding rather than a special-purpose API [D01:DAT-009].

**Table 7.4 — Normative requirements: provider lifecycle**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-006 | Every provider MUST implement the eight-state machine of Table 7.2 with exactly the transitions of Table 7.3; transitions outside Table 7.3 MUST be rejected and diagnosed with the current state and attempted operation. | Unit or property test (lifecycle transition corpus) | core-1.0 | retained item 92; [SRC-A §20.3, App. A.5] |
| AVUI-DAT-007 | Every provider state transition MUST be published to diagnostics as a `provider.state.changed` event carrying provider address, previous/current state, reason, and error digest where applicable, and MUST be bindable like any other event source. | Unit or property test; Schema validation test (event schema) | core-1.0 | retained item 92; D01:DAT-009; [file 04, §5.6.4] |
| AVUI-DAT-008 | A provider that exhausts its retry budget MUST enter `FAILED` and continue slow-interval probing per §7.3.4 (self-healing); `FAILED` MUST NOT discard last-good data, and permanent give-up MUST NOT occur without an explicit stop. | Soak, fuzz, or failure-injection run (kill and restore the data source) | core-1.0 | DS:DATA-016; [SRC-B §6.2] |

#### 7.1.3 The sample envelope

Provider output is wrapped in a typed, immutable envelope (retained item 93) [SRC-A §20.4], so bindings can reason about freshness, order, provenance, and quality instead of receiving unqualified values. Schema 7.1 fixes the envelope; Table 7.5 defines the fields.

**Schema 7.1 — Sample envelope (`avui.sample/v1`, normative)**

```json
{
  "$schema": "avui.sample/v1",
  "value": {"container": "web", "cpu_pct": 12.4, "mem_bytes": 402653184},
  "timestamp_ms": 88123412,
  "wall_timestamp_ms": 1787702400123,
  "sequence": 1042,
  "source_id": "avui://app/ops/provider/container_stats",
  "quality": "good",
  "metadata": {"duration_ms": 38, "exit_code": 0, "records": 17, "malformed": 0}
}
```

**Table 7.5 — Sample envelope fields**

| Field | Type | Rule |
|---|---|---|
| `value` | any schema-typed payload | The sample itself: scalar, mapping, or record batch. For structured parsers, a batch of records; each record carries its own buffer-monotonic identity assigned at ingestion (§7.5.1), distinct from this envelope sequence. |
| `timestamp_ms` | integer | Monotonic-clock milliseconds at production; the only timestamp freshness logic uses (AVUI-RUN-037). |
| `wall_timestamp_ms` | integer, optional | Wall-clock milliseconds for display and logging only; never used for scheduling or staleness. |
| `sequence` | integer | Strictly monotonic per provider instance; gap detection of §7.5.3 consumes it. |
| `source_id` | string | The provider's `avui://` address ([file 02, §3.5]); provenance survives fan-out and coalescing. |
| `quality` | enum | `good`, `stale`, `degraded`, `error`; set by the provider manager from lifecycle state and parse results, consumed by freshness presentation (§7.6.5). |
| `metadata` | map | JSON-serializable run facts: exit code, duration, byte and record counts, malformed count, truncation flags. Secrets are redacted before metadata is recorded (AVUI-DAT-040). |

**Table 7.6 — Normative requirements: sample envelope**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-009 | Every provider sample MUST be delivered in the envelope of Schema 7.1 with all required fields populated; freshness and ordering decisions MUST use `timestamp_ms` (monotonic) and `sequence`, never wall-clock time. | Schema validation test; Unit or property test | core-1.0 | retained item 93; [SRC-A §20.4]; DS:DATA-030 |

### 7.2 Provider Types

#### 7.2.1 The provider type matrix

The framework ships the provider types of Table 7.7 (retained items 94, 107) [SRC-A §20.5; SRC-B §6.1]. Each type is registered under a stable type name independent of its implementation class name (AVUI-WID-002's rule applies to providers identically), declares pull or push mode, and inherits the lifecycle, envelope, and scope obligations of §7.1. HTTP and stream/socket providers are extension providers with `optional-capability` applicability [RAT §8]: they are present only when the declared capability profile enables them, and the network or IPC capability grants of [file 14] apply.

**Table 7.7 — Provider type matrix**

| Type (registered name) | Mode | Acquisition mechanism | Default merge (§7.4.2) | Release applicability | Typical use |
|---|---|---|---|---|---|
| `static` | pull, once | Fixed value or record list from configuration or code | replace | core-1.0 | Menus, fixed headers, seeded forms |
| `callable` | pull | Invokes a registered, trusted sync/async callable within the provider scope | replace | core-1.0 | In-process metrics, computed values |
| `timer` | push | Scheduler ticks from the monotonic clock; virtual time in tests | replace | core-1.0 | Clocks, periodic triggers, countdowns |
| `file` | pull (read) or push (tail) | Whole-file reads with size limits, or follow mode with rotation detection (truncate/replace/rename policy declared) | replace (read); append (tail) | core-1.0 | Logs, `/proc` files, drop folders |
| `command` | pull | Per-execution child process per §7.3 | replace (snapshot) | core-1.0 | `ps`, `df`, `kubectl get` snapshots |
| `command-stream` | push | Long-lived child process read incrementally per §7.3 | append | core-1.0 | `journalctl -f`, `tail -F` equivalents |
| `system` | pull | Platform APIs for CPU, memory, process, filesystem, and network counters | replace | core-1.0 | System dashboards |
| `http` | pull | Controlled HTTP requests through the declared network stack | replace | optional-capability | JSON APIs |
| `stream-socket` | push | UNIX/TCP socket or pipe line/event stream | append | optional-capability | Local agents, telemetry feeds |
| `channel` | push | Subscribes to the typed pub/sub channels of [file 04, §5.6.9] and normalizes channel records into the envelope stream | append | core-1.0 | In-process event/metric feeds, agent transcript plumbing |
| `combined` | pull or push | Derives a value from two or more providers under a declared synchronization policy (`latest-all`, `latest-any`, or join by sequence window) | declared per instance | core-1.0 | Status aggregation, computed panels |
| `test` | declared per script | Deterministic scripted values, latency, and fault injection driven by the virtual clock | declared per script | core-1.0 | Golden tests, record/replay, soak harness |

Channel-style feeds — records arriving over the typed pub/sub channels of [file 04, §5.6.9] — are realized by the core `channel` provider type of Table 7.7, which applies ordinary push-mode provider mechanics (subscribe against a sink, envelope normalization, lifecycle FSM) to an in-process channel subscription. Because `channel` is a `core-1.0` type, typed-channel feeds never depend on the `optional-capability` `stream-socket` provider, and the channel itself remains a messaging mechanism, never an acquisition loop.

The `test` provider deserves explicit treatment because it is a conformance instrument, not a convenience (retained item 107) [D01:DAT-024]. A test provider executes a declared script of (delay, value-or-error) steps against the deterministic virtual clock of [file 03, §4.4.4]: fixed sequences, controlled latency, injected spawn failures, timeouts, malformed output, sequence gaps, and floods. Because it shares the lifecycle, envelope, and queue path with production providers, the headless golden tests of [file 15] exercise the identical code paths that production command providers use; determinism comes from virtual time and scripted inputs, not from a parallel mock implementation. Fault injection covers at minimum: non-OK exit codes, timeout expiry, mid-stream kill, output-limit overflow, malformed records, and sustained overload for the backpressure assertions of §7.5.2.

**Table 7.8 — Normative requirements: provider types**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-010 | The framework MUST provide the `core-1.0` provider types of Table 7.7 (`static`, `callable`, `timer`, `file`, `command`, `command-stream`, `system`, `channel`, `combined`, `test`) registered under stable type names; `http` and `stream-socket` MUST be extension providers valid only when the declared capability profile enables them. | Unit or property test (per-type checklist executed headlessly); Profile conformance test (capability-profile declaration) | core-1.0 | retained items 94, 107; [SRC-A §20.5]; [RAT §8] |
| AVUI-DAT-011 | The `test` provider MUST execute deterministic declared scripts of values, latencies, and faults against the injected virtual clock, MUST traverse the same lifecycle/envelope/queue path as production providers, and MUST support at least non-OK exits, timeouts, mid-stream kills, output-limit overflow, malformed records, and sustained-flood injection. | Unit or property test; Headless golden display-list test | core-1.0 | retained item 107; D01:DAT-024 |

### 7.3 Command and Process Providers

#### 7.3.1 Execution forms

Command providers execute external programs. The execution declaration has three mutually exclusive forms, in descending order of preference (retained item 95; C-12; D-14) [SRC-B §6.2; SRC-A §20.7]:

1. **`argv` list** — the preferred and default spelling: an explicit executable plus an argument array, passed to the operating system's exec facility without a shell intermediary.
2. **`cmd` string** — a convenience spelling tokenized with POSIX-shell lexical rules (`shlex.split(posix=True)` semantics in Python; the equivalent tokenizer in C++) and then executed exactly like the `argv` form, **without** a shell. Tokenization is a parse-time convenience, not an execution mode: pipes, redirections, and expansions in a `cmd` string are syntax errors, not shell features.
3. **`shell: true`** — an explicit trusted escape hatch that routes the string through the platform shell. Declaring it marks the containing configuration document as an executable artifact (AVUI-CFG-001), produces a startup warning naming the provider and its config location, and is rejected outright at validation time when the document was loaded from a non-owner-writable path or when `--no-shell` is in force (AVUI-CFG-002) [DS:DATA-010]. Trust-profile gating — `inspect-only` permits no execution at all; `restricted` permits allowlisted providers and forbids `shell: true` — is spelled declaratively through the configuration keys owned by [file 07], while the trust-profile permission matrix and threat model that define those profiles are owned by [file 14] [RAT §4].

The surrounding execution declaration carries: `cwd` (working directory, default inherited); `env` (a mapping merged over the inherited environment by default; `env_clear: true` starts from an empty environment so `env` is exhaustive); the scheduling and limit fields of §7.3.4; `stderr` disposition (§7.3.2); `ok_exit_codes` (default `[0]`); `encoding` and `errors` for output decoding; and the parser declaration of §7.4.1. A configuration document that declares any of these execution forms is executable content regardless of trust profile; this is the C-12 resolution that replaces the legacy "config is trusted as code" phrasing with precise profile semantics.

#### 7.3.2 Process management

Process supervision follows one rule: the framework manages process trees, not processes, on every supported platform [SRC-B §6.2; SRC-C N-32].

- **Isolation of execution.** Child processes are spawned and supervised from a worker context — a bounded executor thread or a worker process under the policy-driven isolation of [file 03, §4.2.5] — never on the UI-writer context (AVUI-RUN-040). Output is read incrementally into a bounded buffer; exceeding `max_output` (default 8 MiB) terminates the process tree and yields a truncation error rather than consuming memory [DS:DATA-011].
- **Process trees.** On POSIX, each child starts in its own process group (session); timeout and cancellation target the group with the signal sequence `TERM` → grace (`kill_grace`, default 2.0 s) → `KILL`, so a pipeline such as `sh -c 'a | b'` cannot orphan its downstream members [DS:DATA-012]. On Windows, each child is assigned to a Job Object configured to kill the tree on close, and termination uses the job object so descendant processes are included; where job assignment is unavailable, the documented fallback is tree enumeration plus termination, with the limitation recorded in diagnostics. The configured `kill_signal` (default `TERM`) replaces `TERM` where the platform supports signals.
- **Stderr discipline.** `stderr` supports four dispositions: `capture` (default; retained for diagnostics), `log` (forwarded to the structured log of [file 13]), `merge` (folded into stdout before parsing), and `ignore`. Child stderr is never written to the terminal under any circumstance: in raw or alternate-screen mode that output would corrupt the display (the OBS-001 stdio rule of [file 13]) [DS:DATA-017].
- **Error records.** A failed execution — non-`ok_exit_codes` exit, timeout, spawn failure, or output truncation — produces a structured error record containing the exit code or signal, the first 2 KiB of captured stderr, the duration, and the provider address; the record is retrievable through the inspector and the widget error surface of [file 05, §6.1.2], drives the lifecycle transitions of Table 7.3, and feeds the retry policy of §7.3.4 [DS:DATA-016].

#### 7.3.3 Parameter binding into argv

Command providers accept bound parameters — values supplied by bindings, control-plane operations, or command arguments — through declared parameter slots (retained item 98) [SRC-B §6.2, DS:SEC-012]. Substitution follows three rules:

1. **Element substitution.** A bound value is inserted as exactly one argv element. It is never re-tokenized: a value containing spaces, quotes, or shell metacharacters stays one element, because exec-style invocation needs no quoting and permits none to be applied implicitly.
2. **Quoting only under explicit shell mode.** Only when `shell: true` is declared does the runtime apply shell quoting (POSIX `shlex.quote` semantics; the documented Windows command-line convention on that platform), and the resulting command line is flagged in diagnostics as shell-quoted.
3. **Rebind semantics.** Changing a parameter value cancels any in-flight run through the provider scope's cancellation (process-tree termination with the §7.3.2 grace sequence) and schedules an immediate new run with the updated argv, rather than waiting for the next interval. A missing or type-invalid parameter is a binding error processed by the §7.6.4 failure policy; the runtime never guesses an empty-string substitution.

#### 7.3.4 Scheduling, retry, and freshness parameters

Polling behavior is fixed by the parameters of Table 7.9 (retained item 99) [SRC-B §6.2, §6.4; SRC-A §20.6]. All intervals derive from the monotonic clock (AVUI-RUN-037); wall-clock scheduling is forbidden. Providers attached to views that are not active are suspended while the view is inactive, and run immediately on revival rather than waiting out their interval [DS:DATA-032]; the view warmth machine itself is owned by [file 03, §4.3.2].

**Table 7.9 — Scheduling parameter table**

| Parameter | Default | Semantics |
|---|---|---|
| `interval` | none (required for polling providers) | Nominal period between runs, measured **from completion** of the previous run unless `interval_from: start` is declared; from-completion measurement makes load self-limiting when a run exceeds its interval [DS:DATA-014]. |
| `interval_from` | `completion` | `completion` or `start`; `start` is available for wall-alignment needs but risks overlap, which §7.3.5 then governs. |
| `initial_delay` | 0 | Delay before the first scheduled run. |
| `run_on_start` | true | Run once immediately at `READY`, independent of `initial_delay`. |
| `timeout` | 30 s | Per-run execution limit; expiry triggers the §7.3.2 kill sequence and counts as a failure. |
| `jitter` | ±10% | Symmetric randomization of each scheduled interval, drawn as `interval × (1 + U(−j, +j))`; the recommended range is 5–10% so many providers sharing an interval do not phase-lock into a load spike [DS:DATA-015]. Under virtual time, the jitter source is the injected deterministic random stream. |
| `retry.max` | 3 | Consecutive failures tolerated before the provider enters `FAILED`. |
| `retry.backoff` | `exponential` | `exponential` or `fixed`; exponential computes `base × 2ⁿ` clamped at `cap`. |
| `retry.base` / `retry.cap` | 1.0 s / 30 s | Backoff seed and ceiling; after `retry.max` consecutive failures the provider downgrades to a slow probe at the `retry.cap` interval (self-healing per AVUI-DAT-008). |
| `stale_after` | none | Freshness window; when no new good sample has arrived within it, the provider transitions `READY → STALE`. Absence means the provider never auto-stales; lint warns on polling providers without it [SRC-C N-29]. |
| `overlap` | `skip` | The overlap policy of §7.3.5. |
| `coalesce` | latest-value for scalars; append-concat for record batches | Queue coalescing behavior at lane 2 ([file 03, Table 4.7]). |

#### 7.3.5 Overlap policy

When the next scheduled run arrives while a previous run is still executing, the overlap policy of Table 7.10 applies (retained item 95) [DS:DATA-013]. The motivating failure mode is the pileup: a 1 s interval driving a 10 s command with `parallel` spawns ten concurrent processes and takes the host down; `skip` is therefore the default and `parallel` requires an explicit cap.

**Table 7.10 — Overlap policy table**

| Policy | Behavior | Accounting |
|---|---|---|
| `skip` (default) | Do not start a second run; the due run is dropped. | `skipped` counter incremented, surfaced with the §7.5 counters. |
| `queue` | Run immediately after the in-flight run completes; at most one run is queued — a second arrival while one is queued collapses into the queued run. | `queued` and `collapsed` counters. |
| `parallel` | Start concurrently, up to `max_parallel` (default 2, declaration required); arrivals beyond the cap are treated as `skip`. | `parallel_active` gauge plus `skipped` for over-cap arrivals. |
| `kill` | Terminate the in-flight run with the §7.3.2 grace sequence and start fresh. | `killed_overlap` counter; the terminated run reports cancellation, not failure (AVUI-RUN-036). |

#### 7.3.6 Sandbox integration hooks

Command providers declare optional sandbox hooks — wrapper chains such as `bwrap` on Linux, `sandbox-exec` on macOS, Job Object limit sets on Windows, or an OCI container runtime — that receive the resolved argv, environment, and working directory and produce the actual command line executed (N-37) [SRC-C §4.6]. Hooks are a **defined integration point, not a security guarantee**: the framework validates the hook declaration (registered hook name, parameter schema, provenance), passes execution parameters through it, and records its use in diagnostics and the audit feed; it does not assert that the hook confines anything. A hook spawn failure is classified as a spawn failure under §7.3.2. The normative sandboxing and trust-profile claims remain owned by [file 14]; the explicit non-protection inherited from [SRC-B §14.2] — the framework does not itself sandbox executed commands — applies unchanged.

**Table 7.11 — Normative requirements: command and process providers**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-001 | A configuration document that declares a process/command provider MUST be classified, reported, and handled by loaders and validators as an executable artifact, independent of the active trust profile. | Schema validation test; Specification review | core-1.0 | C-12; D-20; [SRC-C §1.2]; DS:DATA-010 |
| AVUI-DAT-012 | Command providers MUST default to argv-array execution with `shell: false`; a `cmd` string form MUST be tokenized with POSIX-shell lexical rules and executed without a shell, with shell metacharacter constructs reported as validation errors. | Unit or property test (tokenizer corpus); Schema validation test | core-1.0 | retained item 95; D-14; DS:DATA-010; D01:DAT-016 |
| AVUI-DAT-013 | Command execution MUST occur off the UI-writer context (bounded executor or worker process); output MUST be read incrementally into a bounded buffer, and exceeding `max_output` MUST terminate the process tree and produce a truncation error rather than unbounded memory growth. | Soak, fuzz, or failure-injection run (cross-thread execution stress, output flood) | core-1.0 | DS:DATA-011; AVUI-RUN-040; [SRC-B §6.2] |
| AVUI-DAT-014 | Each child MUST run in its own process group on POSIX (session) or Job Object on Windows; timeout and cancellation MUST terminate the whole process tree with the sequence `kill_signal` → `kill_grace` (default 2.0 s) → `KILL` or the Windows job-object equivalent. | Unit or property test (pipeline orphan detection on POSIX and Windows) | core-1.0 | DS:DATA-012; N-32; [SRC-B §6.2] |
| AVUI-DAT-015 | Child stderr MUST support `capture` (default), `log`, `merge`, and `ignore` dispositions and MUST NOT be written to the terminal under any circumstance; failed executions MUST produce structured error records containing exit code/signal, the first 2 KiB of stderr, duration, and provider address. | Unit or property test; Pseudo-terminal test with a VT parser (display integrity) | core-1.0 | DS:DATA-016, DS:DATA-017 |
| AVUI-DAT-016 | Parameter binding MUST insert each bound value as exactly one argv element without re-tokenization or implicit quoting; quoting MUST be applied only under an explicit `shell: true` declaration and flagged in diagnostics; rebinding MUST cancel the in-flight run and schedule an immediate rerun; missing or type-invalid parameters MUST follow the binding error policy with no implicit empty-string substitution. | Unit or property test (substitution corpus, metacharacter payloads) | core-1.0 | retained item 98; DS:SEC-012 |
| AVUI-DAT-017 | Polling providers MUST honor the scheduling parameters of Table 7.9: interval measured from completion by default, declared jitter (recommended 5–10%), exponential or fixed retry backoff with cap, downgrade to a slow probe interval after `max_failures`, `stale_after` freshness windows, and monotonic-clock scheduling throughout. | Unit or property test (virtual time) | core-1.0 | retained item 99; DS:DATA-014, DS:DATA-015, DS:DATA-016, DS:DATA-030 |
| AVUI-DAT-018 | Providers attached to inactive views SHOULD be suspended and SHOULD run immediately on view revival rather than waiting out the interval. | Unit or property test (virtual time) | core-1.0 | DS:DATA-032 |
| AVUI-DAT-019 | The overlap policies of Table 7.10 MUST be implemented with `skip` as default, `queue` depth at most one, `parallel` requiring an explicit `max_parallel` cap, and `kill` terminating via the §7.3.2 grace sequence; every policy decision MUST be counted. | Unit or property test (overlap injection under virtual time) | core-1.0 | retained item 95; DS:DATA-013 |
| AVUI-DAT-020 | Sandbox hooks MUST be a declared integration point that receives resolved argv, environment, and working directory; the framework MUST validate hook declarations and record hook use, MUST classify hook spawn failure as a spawn failure, and MUST NOT claim that hooks provide security confinement. Declaring a hook is optional for applications; the integration point itself is core. | Specification review; Schema validation test | core-1.0 | N-37; [SRC-C §4.6] |
| AVUI-CFG-002 | A `shell: true` declaration MUST emit a startup warning naming the provider and its config location, and MUST be rejected at validation time when the document was loaded from a non-owner-writable path or `--no-shell` is in force. | Schema validation test; Acceptance scenario run (hostile manifest, AC-08) | core-1.0 | DS:DATA-010; D01:DAT-017; C-12 |

### 7.4 Parsers and Record Handling

#### 7.4.1 The parser matrix

Raw provider output is untrusted byte text. Before any parser runs, the pipeline applies a fixed sanitization order (retained item 97) [SRC-B §6.3]: (1) incremental UTF-8 decoding under the declared `encoding` and `errors` policy; (2) escape-sequence stripping — ANSI/CSI/SGR stripped by default (`strip_ansi`), OSC sequences **always** stripped and never interpreted, including under the opt-in SGR-to-style parsing (`parse_ansi`) available only to designated text views per [file 04, §5.3.4] (AVUI-TXT-006; DS:SEC-011); (3) tab expansion at decode time per [file 04, §5.3.1]; (4) the declared parser. The stripping rule exists because source output must never influence terminal state: a log line carrying `OSC 52` would otherwise write the user's clipboard.

Every parser is a **total function** over its input (AVUI-DAT-022): a malformed record yields either a counted skip or a record carrying an `_error` field, per the parser's declared malformed behavior — never an exception that kills the provider. Malformed counts are first-class metrics, surfaced exactly like dropped counts (§7.5.1), because silent data loss is the most damaging failure mode for a monitoring tool [DS:CMP-021, DS:DATA-021]. Table 7.12 fixes the parser set and per-parser behavior.

**Table 7.12 — Parser matrix: options, output, and malformed-record behavior**

| Parser | Key options | Output shape | Malformed-record behavior | Notes |
|---|---|---|---|---|
| `raw` | — | One record per line, single field `line` | Never malformed after decoding; decode errors follow `errors` policy | `keep_raw` default true |
| `lines` | `strip`, `skip_empty`, `skip_pattern` | As `raw`, with filtering | Skipped lines counted separately from malformed | `skip_pattern` uses the bounded regex rule below |
| `columns` | `header`, `sep` (whitespace or literal), `maxsplit`, `skip_rows`, `names` | Positional or named fields | Short rows padded with nulls or skipped per declaration; both counted | When `names` is given, `maxsplit` defaults to `len(names) − 1`, so `ps -eo pid,comm` splits into exactly two fields even when `comm` contains spaces [DS:DATA-020] |
| `csv` | `delimiter`, `quotechar`, `header`, `dialect` | Mapping records | Unterminated quotes/column-count mismatches yield `_error` records, counted | RFC 4180 quoting; `keep_raw` default false |
| `tsv` | as `csv` with `\t` | Mapping records | As `csv` | — |
| `json` | `path` (JSON Pointer or dotted path), `array` | Records extracted from one document | Undecodable document is one run-level error (sample `quality: error`), not per-record | Whole-document parser; input bounded by `max_output` |
| `jsonl` | `strict` | One record per line | Non-strict (default): bad line → `_error` record, counted; `strict: true`: bad line → run-level error sample | The streaming workhorse for command output |
| `regex` | `pattern` with named groups, `multiline`, `on_nomatch` (`skip`/`raw`/`error`) | Named-group mappings | `on_nomatch` selects counted skip, raw passthrough record, or `_error` record | Per-line execution budget enforced; a pattern exceeding it aborts the parse with a "pattern too slow" run-level error |
| `kv` | `sep` (default `=`), `pair_sep`, `unquote` | Mapping records | Pairs without `sep` skipped and counted | `key=value` streams, `/proc`-style files |
| `proc` | `format` (`stat`, `meminfo`, …) | Typed mappings per well-known format | Format violations → `_error` records, counted | Linux-only formats on other platforms transition the provider to `DEGRADED` (with partial data) or `FAILED` (no producible sample) per Table 7.3, with a diagnostic naming the unsupported format; `UNAVAILABLE` is a view-level availability value ([file 02, Table 3.7]; [file 05, Table 6.4]), never a provider state |
| `passthrough` | — | Records arrive already structured (callable/combined providers) | Non-conforming structures → `_error` records, counted | Schema-validated against the provider's declared record schema |

Two cross-cutting parser rules are normative. First, `keep_raw` (retaining the original line alongside parsed fields) defaults to false for structured parsers (`columns`, `csv`, `tsv`, `json`, `jsonl`, `regex`, `kv`, `proc`) because it roughly doubles memory, and true for `raw` and `lines` where the raw line is the content [DS:DATA-050]. Second, regex evaluation anywhere in the data path is budget-bounded per record, consistent with the bounded-everything invariant and the table-filter guard of [file 05]; the abort path produces a diagnostic, not a hang.

#### 7.4.2 Merge semantics

Parsed records merge into the target model's buffer under one of three policies (retained item 96) [DS:DATA-001, DS:DATA-002]. Defaults follow the provider kind: command and other snapshot-style providers use `replace`; stream and file-tail providers use `append`.

**Table 7.13 — Merge semantics**

| Policy | Behavior | Requirements on the declaration |
|---|---|---|
| `replace` | The incoming batch replaces buffer contents atomically; consumers see the new snapshot in one model transaction. | Default for `command`, `system`, `file` (read), `http`, `static`, `callable`. |
| `append` | Records extend the buffer in arrival order, subject to the eviction policy of §7.5.1. | Default for `command-stream`, `file` (tail), `stream-socket`. |
| `upsert` | Each incoming record carries a stable key; records whose key already exists replace the existing record **in place**, preserving buffer order; new keys append. | Config-time validation: the target model MUST declare a `key` field, and that field MUST exist in the record schema with a type compatible with equality comparison — violations are config validation errors before terminal mode. Runtime behavior: a record whose key value is missing or null is counted malformed and skipped; duplicate key values within one incoming batch resolve deterministically to the last record in batch arrival order, with each collapse counted in a `key_collisions` counter surfaced with the §7.5 counters. |

The upsert rule exists for `ps`-style refreshes: replacing rows in place by key means a two-second process-table poll updates values without destroying the user's selection, cursor, or scroll position, all of which are anchored by stable key (§7.5.1, [file 05, §6.2.6–6.2.7]). Merges apply on the runtime queue as single model transactions so observers never see a half-applied batch.

**Table 7.14 — Normative requirements: parsers and merge**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-021 | The framework MUST provide the eleven parsers of Table 7.12 with their declared options, output shapes, and defaults, including `columns` `maxsplit` defaulting to `len(names) − 1` when `names` is declared, and `keep_raw` defaulting to false for structured parsers and true for `raw`/`lines`. | Unit or property test (parser conformance corpus shared by C++ and Python) | core-1.0 | retained item 97; [SRC-B §6.3]; DS:DATA-020, DS:DATA-050 |
| AVUI-DAT-022 | All parsers MUST be total functions: a malformed record MUST yield a counted skip or an `_error` record, MUST be reflected in surfaced malformed counts, and MUST NOT raise an exception that kills or degrades fatally the provider; regex evaluation MUST be budget-bounded per record. | Soak, fuzz, or failure-injection run (arbitrary-byte parser corpus); Unit or property test | core-1.0 | retained item 97; DS:DATA-021; [SRC-C §3.7] |
| AVUI-DAT-023 | Provider output MUST pass the sanitization pipeline of §7.4.1 before parsing: ANSI sequences stripped by default and OSC sequences always stripped and never interpreted, with SGR-to-style parsing available only as a per-view opt-in that still strips OSC. | Unit or property test (injection corpus: OSC 52, OSC 8, title sequences); Specification review | core-1.0 | retained item 97; DS:SEC-011; AVUI-TXT-006 |
| AVUI-DAT-024 | Models MUST support the merge policies of Table 7.13 with kind-based defaults; `upsert` MUST require a declared stable key validated at config time, MUST replace matching records in place preserving buffer order, MUST treat a record with a missing key value as counted malformed, MUST resolve duplicate keys within one batch deterministically to the last record in arrival order with the collapses counted, and every merge MUST apply as one atomic model transaction on the runtime queue. | Unit or property test (merge algebra: replace/append/upsert over scripted batches) | core-1.0 | retained item 96; DS:DATA-001, DS:DATA-002 |

### 7.5 Buffers, Backpressure, and Streaming

#### 7.5.1 Bounded buffers and record identity

Every record-bearing model holds its records in a bounded buffer (retained item 100) [SRC-B §3.5]. The buffer contract is: configured `capacity` (default 10 000 records); an eviction policy from Table 7.15; a cumulative `dropped` counter; and a per-buffer monotonic record identity (`record.seq`) assigned at ingestion, which serves as the scroll and selection anchor.

**Table 7.15 — Buffer eviction policies**

| Policy | Behavior | Intended use |
|---|---|---|
| `drop-oldest` (default) | Classic ring: the oldest records are evicted as new records arrive. | Log tails, metrics streams |
| `drop-newest` | New records are refused once full. | "First N errors" capture |
| `block` | Backpressure is applied to the source: reads pause until capacity frees. | File replay, exact processing where loss is unacceptable |
| `summarize` | Evicted runs of records collapse into a synthetic marker record ("… N older rows") that carries the count. | Tables where visible totals matter |

Three presentation rules bind the buffer to the widgets of [file 05]. First, `dropped` and malformed counts are never silent: they surface in the widget footer when stats are enabled, in metrics, and in the inspector [DS:CMP-021]. Second, scroll anchoring is by record identity, not index: when the viewport is pinned to the newest record (tail/follow mode), arriving records keep it pinned; when the user has scrolled away, the viewport holds its anchor record's position across evictions, and if the anchor itself is evicted the view clamps and displays the marker `↑ older data evicted` rather than jumping content under the user's cursor [DS:CMP-022]. Third, tail/follow is a per-view state (the TextView `FOLLOWING` dimension of [file 05, §6.2.4]) with explicit pause/resume; filtering never mutates the buffer, only the view's index vector.

#### 7.5.2 The end-to-end backpressure chain

A push source such as `journalctl -f` can produce 50 000 lines per second, faster than any terminal can paint. Backpressure is therefore specified as a chain of bounded stages, each with a declared overflow behavior (retained item 101) [SRC-B §6.5; SRC-A §20.12]:

**Table 7.16 — Backpressure chain**

| Stage | Mechanism | Bound (default) | Overflow behavior |
|---|---|---|---|
| 1. Read | Reader batches lines into groups | 512 lines or 50 ms, whichever first | Batching bounds message rate; the reader never emits per-line messages |
| 2. Buffer | The §7.5.1 bounded buffer | `capacity` (10 000 records) | Eviction per Table 7.15; `dropped` counted and surfaced |
| 3. Queue | Runtime queue lane 2, owned by [file 03, Table 4.7] and cited here only | 1024 messages (the [file 03] default) | Lane-2 coalescing and overflow are normative in [file 03, Table 4.7], not redefined here: coalescing by `(provider, binding)` key — record batches concatenate, scalars last-wins — and non-coalescible overflow drops oldest with counting |
| 4. Binding | Per-binding delivery mode and bounded queue of §7.6.2 (`update`, `queue`) | `queue.depth` (default 64 envelopes) | Delivery mode selects `latest-value` (scalar default), `every-sample`, `sample-every-N`, or `window` aggregation; a full binding queue applies the declared overflow policy: `coalesce-latest` (scalar default), `drop-oldest` with counting, or `pause-upstream` where the provider supports flow control |
| 5. Render | Frame cap at `target_fps` ([file 04, §5.2.5]) | 30 fps default | A widget receiving 50 deltas between frames paints once; damage coalesces geometrically |

The chain's degradation law: under sustained overload the system shows the most recent N records and reports M dropped; it never grows memory without bound, never blocks the frame pipeline, and never loses the ability to quit (AVUI-RUN-039's fairness guarantee covers the queue portion) [DS:DATA-040]. The conformance evidence is the soak scenario inherited from [SRC-B §6.5]: `yes | head -c 500M` fed through a stream provider for ten minutes, asserting an RSS ceiling, sub-100 ms input response, and exact dropped accounting — a scenario carried into the acceptance chapter [file 15].

#### 7.5.3 Streaming primitives

Agent transcripts, tail-followed logs, and socket feeds share one streaming substrate (N-16) [SRC-C §4.2]. Three adapter types normalize upstream shapes into the envelope stream of §7.1.3: token adapters (partial-completion chunks, coalesced into render-friendly batches aligned to the frame cadence), line adapters (newline-delimited records with incremental UTF-8 decoding across chunk boundaries), and event adapters (already-structured event objects). All three sit behind the §7.5.1 bounded buffer and the §7.5.2 chain; none is exempt.

Ordering policy is explicit. Each stream declares a sequence source (envelope `sequence` or an upstream sequence field). Gap detection compares consecutive sequence numbers: a gap increments a `sequence_gaps` counter and optionally inserts a synthetic gap-marker record carrying the missing range, so a transcript shows "messages lost here" rather than silently omitting them. Late and out-of-order data follow one declared policy per stream: `accept-if-newer` (append, since order is advisory), `reorder-window` (buffer up to a declared bounded window, then flush in sequence order), or `drop-late` (discard and count). The agent/REPL transcript profile of [file 09] builds on these primitives; this chapter owns the primitives themselves.

**Table 7.17 — Normative requirements: buffers, backpressure, streaming**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-025 | Every record-bearing model MUST hold records in a bounded buffer with declared capacity (default 10 000) and one eviction policy from Table 7.15; cumulative `dropped` and malformed counts MUST be maintained and surfaced in the widget footer (when stats are enabled), in metrics, and in the inspector; silent data loss MUST NOT occur. | Unit or property test (buffer accounting); Headless golden display-list test (footer counters) | core-1.0 | retained item 100; DS:CMP-021; [SRC-B §3.5] |
| AVUI-DAT-026 | Scroll anchoring MUST use per-buffer monotonic record identity, not indices: a viewport at the newest record MUST stay pinned in tail/follow mode, a scrolled-away viewport MUST hold its anchor record across evictions, and eviction of the anchor MUST clamp the view and display the `↑ older data evicted` marker. | Headless golden display-list test (eviction-under-scroll corpus) | core-1.0 | retained item 100; DS:CMP-022 |
| AVUI-DAT-027 | The backpressure chain of Table 7.16 MUST be implemented end to end — read batching, bounded buffer, bounded queue with declared coalescing, per-binding policy, and render cap — and under sustained overload the system MUST degrade to "most recent N records, M dropped" without unbounded memory growth, a blocked frame pipeline, or loss of quit/input responsiveness. | Soak, fuzz, or failure-injection run (500 MiB firehose scenario); Acceptance scenario run (AC-11) | core-1.0 | retained item 101; DS:DATA-040; D01:DAT-007, D01:DAT-008 |
| AVUI-DAT-028 | Scalar bindings MUST default to the `latest-value` update mode; every binding MUST be fronted by a bounded queue (default depth 64 envelopes) with a declared overflow policy (`coalesce-latest`, `drop-oldest`, or `pause-upstream` where the provider supports flow control); stream/log bindings MUST declare bounded retention or an explicit non-default overflow policy rather than relying on the scalar default. | Soak, fuzz, or failure-injection run; Schema validation test (lint) | core-1.0 | retained item 101; D01:DAT-007, D01:DAT-008; [SRC-A §20.12] |
| AVUI-DAT-029 | Streaming adapters MUST provide token, line, and event shapes behind bounded buffers with render-friendly batching; sequence gaps MUST be detected and counted with an optional synthetic gap-marker record, and late/out-of-order data MUST follow one declared policy (`accept-if-newer`, `reorder-window`, or `drop-late`) with drops counted. | Unit or property test (gap/late-data corpus under virtual time) | core-1.0 | N-16; [SRC-C §4.2] |

### 7.6 Models, Bindings, and Transforms

#### 7.6.1 Model types

Providers are not the only source of data: applications own Models directly for state, collections, and forms, and widgets bind to model properties or receive models whole (retained item 102) [SRC-A §20.8]. Table 7.18 fixes the model set. Every model is observable (consumers subscribe to changes through the reactivity rules of [file 02, §3.4]), addressable as `avui://app/{app}/model/{id}` per [file 02, §3.5], and registered with the application so the inspector and the control plane of [file 10] can enumerate it. Collection models preserve stable keys so selection and scroll anchors survive replacement, upsert, and sorting — the property that makes §7.4.2's upsert semantics visible to the user.

**Table 7.18 — Model types**

| Model | Contents | Key semantics | Typical binding targets |
|---|---|---|---|
| Observable scalar | One typed value with validation and change notification | n/a | Label text, ProgressBar value, status fields |
| Observable object | A mapping of named typed properties | Property names | Forms, detail panels |
| Keyed list | Ordered records with stable keys | Declared key field, unique per list | ListView, Select |
| Selection | Cursor and selected-key sets over a keyed collection | References host-model keys | Shared by list/table/tree widgets |
| Tree | Nodes with parent/child structure and stable node keys | Declared node key | TreeView |
| Table | Rows plus column metadata (name, type, width policy, sort/filter participation) per [file 05, §6.2.7] | Declared row key | Table |
| Validation | Field values, per-field errors, form-level validity over an object model | Field names | TextInput, form containers |
| Bounded stream/log | Append-only record sequence in a §7.5.1 buffer | Buffer `record.seq` plus optional declared key | TextView, transcript |

#### 7.6.2 The binding declaration schema

A Binding connects a source path to a target property (retained item 103) [SRC-A §20.9]. Bindings are declared in configuration or created in code; either way the engine resolves them against the same schema, validates them during the pipeline of [file 07] (before terminal mode), and instantiates them under a binding scope so teardown is deterministic. Bindings are addressable (`avui://app/{app}/binding/{id}`, [file 02, §3.5]) so diagnostics and control-plane operations name them stably.

**Schema 7.2 — Binding declaration (`avui.binding/v1`, normative)**

```yaml
bindings:
  - id: cpu_bar_value
    source: provider:cpu_load.value.percent       # provider:/model:/widget: reference + path
    target: widget:cpu_bar.value                  # addressable target + property
    type: float
    direction: one-way                            # one-way | one-way-to-source | two-way
    transform: [clamp_percent]                    # ordered chain; registered names or closed expressions
    on_null: fallback                             # skip | fallback | error
    fallback: 0
    on_error: keep-last-good                      # keep-last-good | assign-fallback | mark-target-error | disable-binding | fail-application
    merge: replace                                # record-batch bindings only: replace | append | upsert (§7.4.2); default from provider kind
    stale_after: 6.0                              # optional binding-level override of the provider freshness window (Table 7.9)
    update: {mode: latest-value}                  # latest-value | every-sample | sample-every-N | window (Table 7.16 stage 4)
    queue: {depth: 64, overflow: coalesce-latest} # bounded binding queue; overflow: coalesce-latest | drop-oldest | pause-upstream
    validate: {min: 0, max: 100}                  # optional target-side validation
```

**Table 7.19 — Binding declaration fields**

| Field | Rule |
|---|---|
| `id` | Unique per application; used in diagnostics and addressing. |
| `source` | A namespaced reference (`provider:`, `model:`, `widget:`) plus a dotted path or JSON Pointer into the envelope `value`. The engine subscribes once per provider regardless of how many bindings reference it (AVUI-DAT-004). |
| `target` | Addressable object plus property; the property's declared type defines the expected type. Two-way and to-source directions additionally require a writable property and a source that accepts writes; otherwise the declaration is a validation error. |
| `type` | Expected value type; mismatches route to `on_error` with received/expected types recorded. |
| `direction` | `one-way` (default), `one-way-to-source`, or `two-way`. Cycles through two-way bindings are detected at graph-build time with a dependency-path diagnostic, consistent with AVUI-STA-006. |
| `transform` | Ordered chain of §7.6.3 safe transforms; empty by default. |
| `on_null` / `fallback` | Policy for null or missing source values: skip the update, assign `fallback`, or treat as error. |
| `on_error` | The failure policy of §7.6.4; silent dropping is not a valid value and not an acceptable default. |
| `merge` | Record-batch bindings only: the §7.4.2 merge policy `replace`, `append`, or `upsert`; the default follows the provider kind per Table 7.13. `upsert` requires the target model's declared key and the config-time validation of Table 7.13. Inapplicable to scalar bindings. |
| `stale_after` | Optional binding-level freshness window that overrides the provider's `stale_after` (Table 7.9) for this binding's stale presentation. Precedence: a declared binding value wins; otherwise the provider window applies; when neither exists the binding never auto-stales. The no-sample-yet rule of §7.6.5 applies before any staleness computation. |
| `update` | Delivery mode from Table 7.16 stage 4: `latest-value` (scalar default), `every-sample`, `sample-every-N` with required positive-integer `n`, or `window` with required positive `window` duration in seconds. A window collects accepted envelopes until its monotonic deadline and emits their values as one ordered array. |
| `queue` | Bounded per-binding queue ahead of target assignment: `depth` (default 64 envelopes) and `overflow` — `coalesce-latest` (scalar default), `drop-oldest` (counted), or `pause-upstream` where the provider supports flow control. |
| `validate` | Optional target-side validation applied after transforms; failures route to `on_error`. |

#### 7.6.3 Safe transforms

Declarative transforms come from exactly two sources (retained item 104; D-15) [SRC-A §20.10; DS:CFG-021]:

1. **Registered names.** The transform registry (a typed registry of [file 13]) maps stable names to trusted implementations. Built-ins cover numeric conversion, rounding, scaling, and clamping; formatting, units, and percentages; safe path selection from mappings; default/coalesce; list map/filter with registered predicates; table row projection; timestamp formatting; and boolean/comparison composition.
2. **The restricted value-transform grammar.** A small closed expression language owned by this chapter for computing values in binding transform chains: literal values, path references into the bound value, comparisons, boolean operators, and a whitelist of pure functions (`len`, `abs`, `min`, `max`, `round`, `startswith`, `match`). The grammar forbids attribute access, name lookups outside the whitelist, imports, comprehensions with side effects, and dunder names; parsing rejects anything else at validation time. This grammar is not the shared selector predicate core owned by [file 08]: style selectors ([file 04, §5.5.1]) and tag queries ([file 08]) *match and select* objects through that shared core, whereas value transforms *compute new values*; the two grammars are specified independently, and neither imports the other's surface or function set.

Three bounds make this safe by construction: arbitrary eval is forbidden everywhere in configuration, bindings, and transforms (no `eval`/`exec`/pickle, matching the security invariants of [file 14]); execution is bounded — a declared node-count ceiling at parse time and a per-invocation time budget at run time, with overruns routed to the binding error policy; and there is no ambient access — a transform sees only its input value and declared constants, never the application, widget tree, filesystem, or environment. Transform execution that is CPU-heavy is movable to managed workers per [file 03, §4.2.5] [D01:DAT-025].

#### 7.6.4 Binding error diagnostics and failure policies

Binding failures are diagnosed with enough context to fix them without a debugger (retained item 105) [SRC-A §20.11]. Every binding error record carries: the binding ID and its config source location (file/line/column per the validation pipeline of [file 07]); the source and target addresses; the received type and the expected type; the failing transform name and its position in the chain; the provider sample sequence where applicable; and the policy that was applied. The applied policy is one of:

- `keep-last-good` — retain the previous value, mark the target stale;
- `assign-fallback` — assign the declared fallback value;
- `mark-target-error` — place the target widget's availability dimension in `ERROR`, driving the [file 05, §6.1.2] presentation;
- `disable-binding` — detach the binding after a declared consecutive-failure count, with a diagnostic;
- `fail-application` — escalate to the application error boundary of [file 14], for bindings whose failure is meaningless to continue from.

Silent dropping is forbidden: every failed update increments a per-binding error counter visible in the inspector regardless of policy [D01:DAT-020].

#### 7.6.5 Freshness presentation

Freshness is the projection of provider lifecycle state and sample `quality` onto widget presentation (retained item 106) [SRC-A §20.13]. This chapter owns the mapping; the widget-side rendering (glyphs, styles, semantic-tree exposure) is owned by [file 05, §6.1.2].

**Table 7.20 — Freshness presentation mapping**

| Freshness | Derived from | Presentation rule |
|---|---|---|
| No sample yet | Provider `CREATED` or `STARTING`, or `READY` before the first good sample | Loading presentation of [file 05, Table 6.4]; freshness windows do not run — staleness ages are measured only from the first good sample, so a provider that has never produced is never shown as stale. |
| Good | Provider `READY`, latest sample `quality: good` | Normal rendering. |
| Stale | Provider `STALE`, or sample age beyond the applicable freshness window (binding `stale_after` override, else the provider window) | Last-good content remains visible, rendered distinguishably (dim/badge plus elapsed-age text); never color alone. |
| Degraded | Provider `DEGRADED`, or sample `quality: degraded` | Degraded indicator plus the last-good or partial content; diagnostic retrievable via the inspector. |
| Error | Provider `FAILED`, sample `quality: error`, or binding error policy `mark-target-error` | Error placeholder with a display-safe summary; last-good content may remain visible but is visually distinct from fresh data. |

The load-bearing rule: a last-good value may remain on screen indefinitely, but an application that shows last-good data indistinguishably from fresh data is non-conformant [D01:DAT-021]. All four freshness states are visually and semantically distinct and survive monochrome terminals through non-color indicators, per the distinctness rule AVUI-WID-008 of [file 05]; the no-sample-yet row maps onto the loading presentation state rather than adding a fifth freshness value.

#### 7.6.6 Worked example: argv → JSONL → bounded table

The following complete wiring (YAML serialization; the JSON serialization is identical data per [file 07]) declares a command provider whose argv contains one bound parameter, parses its JSONL output, upserts into a bounded table model, and presents freshness and errors. The monitored helper `hostmon` is illustrative.

```yaml
providers:
  container_stats:
    type: command
    argv: ["hostmon", "collect", "--format", "jsonl", "--host", "{params.host}"]
    params: {host: "edge-01"}                # bound as one argv element (AVUI-DAT-016)
    shell: false                             # default; shown for emphasis
    interval: 2.0                            # from completion (Table 7.9)
    timeout: 5.0
    jitter: 0.1
    stale_after: 6.0
    retry: {max: 3, backoff: exponential, base: 1.0, cap: 30.0}
    overlap: skip
    max_output: 8MiB
    stderr: capture
    ok_exit_codes: [0]
    parser: {kind: jsonl}

models:
  containers:
    type: table
    key: container
    columns:
      - {name: container, type: string}
      - {name: cpu_pct, type: float}
      - {name: mem_bytes, type: int}
    buffer: {capacity: 10000, eviction: drop-oldest}

bindings:
  - id: containers_feed
    source: provider:container_stats
    target: model:containers.rows
    merge: upsert                              # stable key `container`; in-place refresh
    stale_after: 6.0                           # binding-level override (here equal to the provider window)
    on_error: keep-last-good

views:
  main:
    children:
      - type: table
        id: container_table
        model: model:containers
```

The end-to-end trace: (1) at `READY`, the provider executes `hostmon collect --format jsonl --host edge-01` — the parameter `{params.host}` is substituted as exactly one argv element; (2) output is decoded, OSC/ANSI-stripped, and parsed line-by-line as JSONL; a line that fails to parse becomes an `_error` record and increments the malformed count without affecting the run; (3) each batch arrives as a Schema 7.1 envelope with `quality: good` and merges into the `containers` model by upsert on `container`, updating changed rows in place so the table's selection and scroll anchor survive; (4) if a run fails — non-zero exit, timeout, or truncation — the provider transitions `READY → DEGRADED`, keeps the last-good table visible and distinguishable, records the error, and retries with exponential backoff; three consecutive failures move it to `FAILED` at the 30 s probe interval, and the table shows the error presentation until a probe succeeds; (5) if no good sample arrives within 6.0 s, the provider is `STALE` and the table renders the stale treatment with elapsed age; (6) if the user rebinds `params.host` (for example through a host switcher), the in-flight run is cancelled with the TERM → 2 s → KILL group sequence and a new run starts immediately; (7) under output flood, the 8 MiB cap kills the run with a truncation error, and the buffer/queue/render chain of Table 7.16 guarantees bounded memory with visible dropped counts throughout.

**Table 7.21 — Normative requirements: models, bindings, transforms**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DAT-030 | The framework MUST provide the model types of Table 7.18 as observable, addressable, application-registered objects; application-owned models MUST exist independently of any provider. | Unit or property test (application-registry enumeration); Specification review | core-1.0 | retained item 102; D01:DAT-010; [SRC-A §20.8] |
| AVUI-DAT-031 | Collection models (keyed list, tree, table, stream/log) MUST preserve stable keys so that selection, cursor, and scroll anchors survive replacement, upsert merge, and sorting. | Unit or property test (selection-preservation corpus); Acceptance scenario run (AC-07) | core-1.0 | retained item 102; D01:DAT-011; [SRC-A §20.8] |
| AVUI-DAT-032 | Every binding MUST resolve against Schema 7.2: source path, target property, expected type, direction, transform chain, null policy, error/fallback policy, merge policy for record-batch bindings, optional binding-level `stale_after` override, update mode, bounded-queue depth and overflow policy, and optional validation; invalid targets or incompatible types MUST fail validation with source-path diagnostics before terminal mode. | Schema validation test; Unit or property test | core-1.0 | retained item 103; D01:DAT-012, D01:DAT-013 |
| AVUI-DAT-033 | Two-way and one-way-to-source bindings MUST be permitted only where the target property is writable and the source accepts writes; binding cycles MUST be detected at graph-build time with a dependency-path diagnostic. | Schema validation test (cycle corpus) | core-1.0 | retained item 103; AVUI-STA-006; [SRC-A §20.9] |
| AVUI-DAT-034 | Binding failures MUST apply one of the declared policies (`keep-last-good`, `assign-fallback`, `mark-target-error`, `disable-binding`, `fail-application`); silent dropping MUST NOT occur as a policy or default, and every failed update MUST increment a per-binding error counter visible in the inspector. | Soak, fuzz, or failure-injection run; Unit or property test (inspector error counters) | core-1.0 | retained item 103; D01:DAT-020; [SRC-A §20.11] |
| AVUI-DAT-035 | Declarative transforms MUST resolve to registered names from the transform registry or to the restricted value-transform grammar of §7.6.3; arbitrary `eval`/`exec`, ambient object access, imports, attribute traversal, and comprehensions with side effects MUST NOT be available to declarative transforms. | Threat-model or risk analysis; Schema validation test (hostile transform corpus) | core-1.0 | retained item 104; D-15; D01:DAT-014, D01:DAT-015; DS:CFG-021 |
| AVUI-DAT-036 | Transform execution MUST be bounded (declared parse-time complexity ceiling and run-time per-invocation budget), MUST route overruns to the binding error policy, and CPU-heavy transforms MUST be movable to managed workers off the UI-writer context. | Performance gate; Unit or property test (budget-exhaustion corpus) | core-1.0 | retained item 104; D01:DAT-025 |
| AVUI-DAT-037 | Binding error records MUST identify the binding ID and config source location, source and target addresses, received and expected types, the failing transform and its chain position, the provider sample sequence where applicable, and the applied policy. | Soak, fuzz, or failure-injection run; Schema validation test (diagnostics record schema) | core-1.0 | retained item 105; D01:DAT-013; [SRC-A §20.11] |
| AVUI-DAT-038 | Freshness presentation MUST implement the four-state mapping of Table 7.20; last-good data retained under stale, degraded, or error freshness MUST be visually and semantically distinguishable from fresh data, with non-color indicators that survive monochrome terminals. | Headless golden display-list test (per state under the `mono` capability profile); Acceptance scenario run (AC-04) | core-1.0 | retained item 106; D01:DAT-021; AVUI-WID-008 |
| AVUI-DAT-039 | Staleness MUST be computed from monotonic-clock sample timestamps against the declared `stale_after`, with a binding-level `stale_after` taking precedence over the provider window where both exist; wall-clock time MUST NOT drive freshness or scheduling decisions. | Unit or property test (virtual time) | core-1.0 | retained items 99, 106; DS:DATA-030; AVUI-RUN-037 |
| AVUI-DAT-040 | Provider and binding diagnostics MUST redact configured sensitive values (secrets, credentials, declared-sensitive fields) before recording in error records, envelope metadata, logs, inspector output, or crash reports. | Soak, fuzz, or failure-injection run (secret-injection corpus) | core-1.0 | N-38; [SRC-B §14]; [file 14] |

### 7.7 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 7 per outline §7 and ratifications: provider contract with pull/push normalization; provider lifecycle FSM (Tables 7.2–7.3); sample envelope schema (Schema 7.1); provider type matrix (Table 7.7); command execution forms with argv default and trusted `shell: true` escape hatch; process-tree management on POSIX and Windows; argv-element parameter binding with rebind semantics; scheduling parameter table (Table 7.9) and overlap policy table (Table 7.10); sandbox hooks as integration point; parser matrix with total/malformed behavior (Table 7.12); merge semantics (Table 7.13); bounded buffers, backpressure chain, streaming primitives (Tables 7.15–7.16); model types, binding declaration schema (Schema 7.2), safe transforms, binding diagnostics, freshness mapping (Table 7.20); argv → JSONL → bounded table worked example (§7.6.6). | AVUI-DAT-001…040, AVUI-CFG-001…002 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: Schema 7.2/Table 7.19 gained binding-declared `merge` (fixing the worked-example/schema mismatch), optional binding-level `stale_after` with stated precedence over the provider window (widget-level `stale_after` removed from the worked example), and a bounded `queue` field (default depth 64) so update modes (Table 7.16 stage 4) are separated from overflow/backpressure policies across AVUI-DAT-028/032; `channel` added as a `core-1.0` push provider type for typed pub/sub channels, removing the dependency on the optional `stream-socket` provider; `proc` parser note corrected (`UNAVAILABLE` is view-level availability, not a provider state); Table 7.13 upsert split into config-time key validation and deterministic runtime duplicate handling (`key_collisions` counter); §7.6.3 now owns the restricted value-transform grammar explicitly distinct from the [file 08] selector predicate core (RAT §5 citation removed for value functions); AVUI-DAT-020 moved to `core-1.0` as an integration point, not a security guarantee; Table 7.20 gained the no-sample-yet rule; lane-2 coalescing reframed as a cite-only reference to [file 03, Table 4.7]; stale §7.6.2 error-policy cross-references corrected to §7.6.4; provenance repaired (`SRC-C §1.2` for executable-artifact content, `DS:CMP-021`/`SRC-B §3.5` for buffer counters, `SRC-B §6.2`/`§14` replacing unverifiable `D01:DAT-018/019`, `N-38` alias form corrected); verification phrases normalized to the [file 00, §1.3.1] registry; CFG ownership wording aligned with [RAT §11] (file 06 owns `AVUI-CFG-001/002`, file 07 continues at `AVUI-CFG-003`, file 14 owns the trust-profile permission matrix). | AVUI-DAT-010, 013, 014, 020, 024, 028, 032, 035, 039, 040, AVUI-CFG-001 | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (5 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. AVUI-DAT-010 release applicability normalized from `core-1.0 (matrix rows as listed)` to `core-1.0`. | AVUI-DAT-017, AVUI-DAT-018, AVUI-DAT-038, AVUI-DAT-039, AVUI-DAT-010 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
