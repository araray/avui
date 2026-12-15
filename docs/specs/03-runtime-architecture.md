## 4. Runtime Architecture, Lifecycle, and Concurrency

**Document control:** version `1.0.0-draft.4`; status: draft; master file `03-runtime-architecture.md` of the 17-file Markdown master set; depends on files 00–02; feeds files 04, 06, 09, 10, 11, 12, 13, and 15, which cite the single-writer invariant, the execution modes, the lifecycle state machines, the runtime queue, the scope/cancellation model, and the framed-envelope wire schema defined here.

- **Last change:** 2026-12-14 — R6 wave-end ratification (AVUI-RUN-051/052 engineering + the Phase-A formalizations AVUI-RUN-054/056/057/058 with the new §4.6.2 and Table 4.11 extension); prior change 2026-12-14 — R4 wave-end ratification (AVUI-RUN-044…047 with the new §4.7 and Table 4.12); prior change 2026-12-13 — R1 wave-end ratification (AVUI-RUN-048…050/053/055 with new §4.6 and Table 4.11); prior change 2026-08-25 — initial draft of chapter 4.
- **Change summary:** specified the four execution modes and mode equivalence; stated the single-writer invariant with its two enforcement mechanisms; fixed the language-neutral concurrency rule and the policy-driven isolation topology; published the corrected framed-envelope wire schema (Schema 4.1); defined the application lifecycle FSM and both view lifecycle machines with their mapping; specified startup/shutdown ordering with aggregated cleanup; specified the runtime queue, scoped tasks, time rules, and fairness; specified the runtime diagnostics interface. R1 wave-end ratification (2026-12-13): ratified five DESIGN 17 rows — RUN-048/049/050/053 (worker handles, lifecycle records, group exclusivity, public cancellation) into the new §4.6.1 and Table 4.11, and RUN-055 (diagnostics worker census) into Table 4.10; Version History renumbered §4.6 → §4.7. R4 wave-end ratification (2026-12-14): ratified four DESIGN 15 rows — RUN-047 (one-transaction view-mode activation) into Table 4.6, and RUN-044/045/046 (public scheduling facade, scheduler-driven transition engine, reduced-motion degradation) into the new §4.7 and Table 4.12; Version History renumbered §4.7 → §4.8. R6 wave-end ratification (2026-12-14): ratified six DESIGN 17 rows — RUN-051 (worker scalar progress: latest-value coalescing on the provider lane, counted rejection, bounded labels, no UI polling) and RUN-052 (per-call deadline_ms, cooperative cancel, typed retry-safe deadline record, fake-clock replay) into Table 4.11 with the new §4.6.2, plus the four Phase-A formalizations RUN-054/056/057/058 (writer-context guard, C++ three-facility surface with the pool-default declared difference, adopt/decline register, foreign-event-loop decline).
- **Affected canonical requirement IDs:** AVUI-RUN-001…058; AVUI-BCK-001…003.
- **Reviewer / approver:** independent reviewer (revision pass 1) / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter defines the language-neutral runtime contract: how an AVUI Application executes (§4.1), who may write to the terminal and how concurrency is structured (§4.2), how applications and views live and die (§4.3), how work is scheduled and cancelled (§4.4), and what the runtime exposes for diagnosis (§4.5). It deliberately does not define language-specific APIs: the C++17+ realization of this contract is owned by [file 11] and the Python 3.11+ realization by [file 12] [SRC-C C-03, D-09]. Rendering phases, damage accounting, and backend capability discovery are owned by [file 04]; provider semantics by [file 06]; the control-plane operation envelope by [file 10]. Requirement tables use the five-field row format of [file 00, §1.1.4]; lifecycle state names for applications and views are written in uppercase throughout — in state machines, mapping tables, requirement rows, event payloads, and diagnostics — matching the approved state dimensions of [file 02, §3.4.1] and the ratified machines of [RAT §6].

### 4.1 Execution Modes

#### 4.1.1 The four execution modes

AVUI supports four execution modes over one semantic core [SRC-C §3.1, retained items 1–5]. The modes differ only in how the application graph and behaviors are supplied and whether a physical terminal is acquired; they never produce separate framework architectures, separate event semantics, or separate lifecycle rules (AVUI-RUN-001).

**Table 4.1 — Execution-mode matrix**

| Mode | Graph and behavior supplied by | Terminal acquisition | Primary consumers | Isolation default |
|---|---|---|---|---|
| Embedded imperative | Host code constructs widgets, providers, commands, and bindings through the library API and invokes the runtime inside an existing process [SRC-A §9.1] | Explicit `run` / context-manager entry by the host | Application developers embedding a TUI; tooling hosts | In-process; optional threads/processes per policy (§4.2.5) |
| Standalone declarative runner | The CLI runner loads a versioned `avui.app/v1` manifest, resolves registered extensions, builds the graph, and runs it [SRC-A §9.2] | Acquired by the runner only after full validation (§4.3.3) | Operators running declarative dashboards and consoles | In-process; optional per-view isolation for standalone deployments |
| Hybrid | A declarative shell is loaded and then augmented by code-registered actions, providers, injected services, or replaced widgets/themes; the builder exposes stable IDs so host code can resolve declared objects, and resolution failures are explicit and typed [SRC-A §9.3] | As per the embedding host or runner | Teams mixing authored layout with programmatic behavior | In-process; optional threads/processes per policy |
| Headless deterministic | Either of the above, executed against the deterministic in-memory Backend with scripted sizes, synthetic input/paste/resize/timer/provider events, fake clock, and failure injection [SRC-A §9.4] | None; the headless Backend stands in | Tests, CI, golden display lists, record/replay, layout inspection | In-process by construction |

The runner mode is capable of implementing useful applications without a custom entry point wherever all required behavior is available through registered extensions; declarative files reference registered names only and never embed arbitrary code, per the declarative-schema chapter [file 07].

#### 4.1.2 Mode equivalence

One semantic core serves all four modes (AVUI-ARCH-003, AVUI-RUN-002). Equivalence is stated at the frame level: because rendering is a pure function of (view models, geometry, resolved styles, capabilities) [file 01, §2.1.2; DS:ARCH-002], identical view models presented to the pipeline produce identical display lists in headless and interactive modes. Equivalence is deterministic *for a fixed frame input*: time-driven ticks and provider deltas are admitted only as explicit frame inputs delivered through the runtime queue and scheduler (§4.4), never as implicit side channels [SRC-C C-11]. An application expressed imperatively and an equivalent application expressed declaratively normalize to the same tree and observable behavior; the builder, not the widgets, performs configuration translation [SRC-A §9.5]. This property is what makes headless golden testing, record/replay, and the acceptance scenarios of [file 15] meaningful.

#### 4.1.3 Explicit startup and shutdown

Starting and stopping an Application are explicit API operations (AVUI-RUN-003; retained item 6). Constructing an Application builds an inert object: no terminal initialization, no signal-handler installation, no global logging configuration, no process-wide hook registration occurs at construction or at library import time [SRC-A §5.4, §25.7; D01:API-007]. Terminal-mode acquisition happens only inside startup (§4.3.3), and every process-global hook the runtime installs — signal handlers, exception hooks, atexit-equivalent handlers — is scoped to the duration of the run and removed at shutdown [DS:API-001, DS:API-002]. This rule is what keeps import cheap, makes embedding into hosts with their own event loops safe, and allows the test harness to construct and discard hundreds of Applications per process.

#### 4.1.4 Exception-safe terminal restoration

Terminal restoration is context-manager/finally-safe across every exit path (AVUI-RUN-004; retained item 9): normal return, application exception, keyboard interrupt, termination and hangup signals, and partial startup failure. Three inherited rules are preserved exactly [DS:API-001, DS:API-002]: terminal acquisition is the first guarded operation of startup and the restoration hook is registered before any subsequent setup step; the restoration sequence runs in a fixed order (leave alternate screen, restore input modes, echo, cursor visibility, backend teardown) with a fallback escape-sequence reset if the orderly path itself fails; and tracebacks and crash output are printed only after restoration completes, so diagnostics never interleave with raw-mode output. The backend-boundary obligations of this contract are stated normatively as AVUI-BCK-001 and AVUI-BCK-002.

#### 4.1.5 Multiple applications per process

There is no mandatory singleton (AVUI-RUN-005; retained item 8). Any number of Applications may coexist in one process, each owning its own runtime queue, scopes, backend instance, and diagnostics; the legacy `ScreenManager` global is an explicitly rejected defect [SRC-A §5.4]. This is required for tests and tooling, which routinely run several Applications headlessly in one process, and for hosts embedding more than one terminal surface. Process-global concerns — signal disposition, the physical terminal — remain host-owned; two Applications that both acquire the same physical terminal is a configuration error diagnosed at startup, not a supported topology.

#### 4.1.6 Managed suspension

Applications occasionally must yield the terminal to a shell, editor, pager, or debugger (retained items 7 and 21). The runtime provides a managed suspension operation (AVUI-RUN-006) that, in order: commits or clears the current frame according to policy; restores canonical terminal behavior through the Backend; pauses input decoding, provider dispatch onto the queue, and rendering; executes or awaits the external activity; re-enters terminal mode; rediscovers dimensions and the relevant capability profile; invalidates the full frame; and restores focus and cursor state [SRC-A §11.7]. A default key binding for suspend (Ctrl-Z) is defined in the merged keymap of [file 04]; suspension during an active modal Overlay is permitted and the overlay stack is preserved across the suspend/resume pair. Resume is always a full-repair event — never an incremental repaint — because the external activity may have emitted arbitrary output.

**Table 4.2 — Normative requirements: execution modes**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-001 | The runtime MUST support four execution modes — embedded imperative, standalone declarative runner, hybrid, and headless deterministic — over one semantic core, per Table 4.1; the modes MUST NOT produce separate framework architectures, event semantics, or lifecycle rules. | Headless golden display-list test (mode equivalence); Specification review | core-1.0 | retained items 1–5; AVUI-ARCH-003 |
| AVUI-RUN-002 | For a fixed frame input, identical view models MUST produce identical display lists in headless and interactive modes; time-driven ticks and provider deltas MUST enter a frame only as explicit inputs delivered through the runtime queue or scheduler. | Headless golden display-list test | core-1.0 | retained item 5; [SRC-C C-11]; DS:ARCH-002 |
| AVUI-RUN-003 | Application construction and library import MUST NOT initialize the terminal, install signal or exception hooks, configure global logging, or register process-global state; startup and shutdown MUST be explicit API operations. | Unit or property test (import/construction side-effect scan); Specification review | core-1.0 | retained item 6; D01:API-007; [SRC-A §25.7] |
| AVUI-RUN-004 | Terminal restoration MUST be context-manager/finally-safe across normal exit, application exceptions (including the keyboard-interrupt, termination-request, and unhandled-exception classes of each language realization), signals, and partial startup failure; diagnostics and tracebacks MUST be emitted only after restoration completes. | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-01) | core-1.0 | retained item 9; DS:API-001, DS:API-002 |
| AVUI-RUN-005 | Multiple Applications MUST be able to coexist in one process, each owning its runtime queue, scopes, backend, and diagnostics; the runtime MUST NOT require a process-wide singleton. | Unit or property test (concurrent headless Applications) | core-1.0 | retained item 8; [SRC-A §5.4] |
| AVUI-RUN-006 | The runtime MUST provide a managed suspension operation that releases terminal control to an external shell/editor/debugger and resumes with terminal re-acquisition, capability and size rediscovery, full-frame invalidation, and focus/cursor restoration. | Acceptance scenario run; Pseudo-terminal test with a VT parser | core-1.0 | retained items 7, 21; [SRC-A §11.7] |

### 4.2 Single-Writer Invariant and Concurrency Model

#### 4.2.1 The single-writer invariant

Exactly one runtime context per Application writes to the terminal (AVUI-RUN-007; principle P-1 in [file 01, §2.1.2]; retained item 14). Workers — threads, executors, subprocesses, provider loops — compute, fetch, parse, and supervise child processes, but they never draw [SRC-B §2.2, §8.2; SRC-A §10.4]. The rationale is inherited and each argument is individually sufficient: the terminal is a single stateful resource whose mode and cursor sequences corrupt under interleaved writes; backend state (curses `SCREEN`, console modes) is process-local and cannot be coherently shared; damage tracking requires one global cell matrix; one deterministic render path is what makes headless conformance testing possible; and exactly one owner must restore the terminal, which is only well-defined if no worker ever wrote to it. Where optional process isolation is enabled (§4.2.5), the owning context is the arbiter role of the legacy design [SRC-B §8.1]; the canonical term remains "UI runtime" per [file 02, §3.1.2].

Enforcement is two-layered, and both layers are normative:

1. **By construction (AVUI-RUN-013).** Public APIs never hand a terminal-capable handle to a worker or task context. Widgets paint only through the bounded, clipped Canvas during the paint phase of a frame and perform no backend I/O [file 02, Table 3.1]; providers and commands receive no Backend reference; the frame pipeline is the only call path that reaches backend output.
2. **By runtime assertion (AVUI-RUN-014).** Debug and test builds assert writer-context identity at every backend write and at every runtime-queue mutation of mounted state; a violation fails loudly with the offending context identity and call site. Production builds may elide the assertions but keep the construction rules, so the invariant holds by design rather than by convention [SRC-B §2.4 C1; D01:CON-001, D01:BCK-006].

#### 4.2.2 The language-neutral concurrency rule

The concurrency model is fixed language-neutrally (AVUI-RUN-008) [SRC-C C-03]: **one UI writer, one explicit runtime queue, and scoped tasks/workers**. Widget-owned threads that perform terminal I/O or mutate mounted render state are forbidden in both implementations [SRC-C C-03]; the state-mutation half of this rule is specified as AVUI-STA-004 in [file 02, §3.4.3]. Five concurrency invariants inherited from the legacy design are preserved as the enforceable core [SRC-B §2.4]:

| Invariant | Rule | Normative binding |
|---|---|---|
| C1 | Only the UI-writer context touches backend output; identity asserted in debug/test builds. | AVUI-RUN-007, AVUI-RUN-014 |
| C2 | Widget and model state is owned by one context; cross-context communication passes through runtime-queue messages, never direct mutation. | AVUI-RUN-009 |
| C3 | No blocking call executes on the UI-writer context; blocking work runs on bounded executors, CPU-heavy work on managed workers or processes. | AVUI-RUN-010, AVUI-RUN-040 |
| C4 | The runtime holds no internal lock across a user-code callback (handlers, hooks, paints). | AVUI-RUN-011 |
| C5 | Signal handlers only set a flag or write a self-pipe byte; all signal handling executes later on the runtime queue. On Windows, console input events and polling replace signals where signals are absent; no implementation assumes a fake SIGWINCH. | AVUI-RUN-012 |

#### 4.2.3 Python realization pointer

The Python 3.11+ realization is asyncio-native: the runtime queue is implemented on the event loop, blocking work moves to bounded thread executors, CPU-heavy or untrusted work to bounded process executors, and a synchronous convenience wrapper is provided that is usable only when no event loop is already running — it fails with a clear diagnostic rather than silently nesting or replacing a host loop [SRC-C D-09; SRC-A §11.6]. The API spelling, executor tuning knobs, and wrapper contract are owned by [file 12]; this chapter fixes only the language-neutral rule of §4.2.2.

#### 4.2.4 C++ realization pointer

The C++17+ realization exposes an explicit run loop, a post-to-UI operation onto the runtime queue, a spawn-worker facility, and futures or coroutines where the selected standard and toolchain support them [SRC-C C-03]. Worker creation uses spawn-equivalent semantics (`fork`+`exec`, `posix_spawn`, or `CreateProcess`); fork-with-threads is never used. The signatures, executor types, and run-loop integration are owned by [file 11].

#### 4.2.5 Policy-driven isolation

Isolation is capability- and policy-driven, not a fixed topology (AVUI-RUN-015) [SRC-C C-02, D-08]. The default deployment is a single in-process runtime. Three escalation steps are available per declared policy: optional worker threads for blocking providers; optional worker processes for untrusted or heavy providers, commands, and plugins; and optional per-view isolation for standalone deployments. The first-class isolation boundaries are providers, commands, and plugins — not every window or view (AVUI-RUN-016); mandatory process-per-view is an explicitly rejected topology (AVUI-ARCH-004). Isolation changes *where* code runs, never *what* it means: lifecycle states, queue semantics, view-model transfer, and failure presentation are identical in-process and across a process boundary, which is why the legacy sequencing rule — pin data-pipeline semantics in one process before moving them behind IPC — is retained [SRC-B §17].

When process isolation is enabled, the role model and supervision rules of the legacy design apply as the isolation-capable profile [SRC-B §8.1, §8.5]:

| Role | Count | Owns |
|---|---|---|
| UI runtime (arbiter) | 1 | terminal, render loop, input, view models, view registry, global event routing |
| View worker | 0..N (one per isolated view) | that view's providers, parsing, buffers, view-model computation |
| Provider/command worker | 0..M (pooled) | heavyweight or untrusted providers; subprocess supervision |

Supervision essentials (AVUI-RUN-017): workers are created with spawn-equivalent semantics; worker standard streams are redirected away from the terminal and workers never receive terminal handles (AVUI-BCK-003); liveness uses heartbeat pings (default 5 s period, two misses trigger termination); parent death is detected via pipe EOF, with `prctl(PR_SET_PDEATHSIG)` on Linux and job objects on Windows; restart uses bounded exponential backoff (default 100 ms doubling, capped at 30 s, at most 8 attempts); a worker that dies transitions its view to `UNAVAILABLE`, keeps the last-known view model displayed with the `stale` decoration, and emits `view.worker.died` (§4.3.2). Worker output accounting — bounded buffers, drop counters, and backpressure — is owned with the provider contract by [file 06].

#### 4.2.6 The shared framed-envelope wire schema

One framed envelope, inherited from the legacy wire protocol [SRC-B §8.3] and corrected for language neutrality, is shared by optional process isolation and by the out-of-process `avui-host` binding mode (AVUI-RUN-018) [RAT §6, §7; SRC-C C-08]. Transports are anonymous pipe pairs, socketpairs, or stdio streams; the framing is identical on all of them.

**Schema 4.1 — Framed-envelope wire format (normative)**

```text
frame    := length || flags || type || payload
length   := uint32 big-endian; counts flags + type + payload; excludes itself
flags    := bit0 compressed(zstd) | bit1..7 reserved (sent zero; a frame with
            any reserved bit set is a reserved-flag violation, §4.2.6)
type     := uint8 message-type code (Table 4.3)
payload  := 0..(ipc.max_frame - 2) bytes, because length includes the 1-byte
            flags and 1-byte type fields; an object conforming to the versioned
            payload schema of its message family, encoded in the negotiated
            codec (MessagePack default; CBOR or JSON by WELCOME negotiation)
```

Connection establishment is a two-message handshake (Table 4.3): the peer sends `HELLO` carrying its role (`view-worker`, `provider-worker`, or `host-client`), identity, process identifier, `protocol: major.minor`, and its capability list; the UI runtime (or `avui-host`) replies `WELCOME` carrying the accepted protocol version, the negotiated codec and compression availability, the run identifier, the peer's initial view spec and configuration subset, and the theme digest of the resolved Theme (AVUI-RUN-020). A major-version mismatch is rejected and the connection closed with a diagnostic; a lower minor version is tolerated by disabling the features negotiated in `WELCOME`, so a stale worker binary launched from a cached build degrades instead of corrupting the session [SRC-B §8.3]. Every payload family carries its own versioned schema identifier, so payload schemas evolve independently of the envelope version.

**Table 4.3 — Framed-envelope message-type registry**

| Code | Name | Direction | Payload summary |
|---|---|---|---|
| `0x01` | `HELLO` | peer → runtime | role, peer id, pid, protocol version, capabilities |
| `0x02` | `WELCOME` | runtime → peer | accepted version, codec, run id, view spec / config subset, theme digest |
| `0x03` / `0x04` | `PING` / `PONG` | both | nonce, monotonic timestamp (heartbeat, default 5 s) |
| `0x10` | `VM_FULL` | worker → runtime | view/component name, revision, full serialized view model, crc32 |
| `0x11` | `VM_DELTA` | worker → runtime | view/component, `base_revision`, delta operation list |
| `0x12` | `VM_REQUEST` | runtime → worker | view/component, reason (`desync` \| `revive` \| `resize`) |
| `0x20` | `EVENT` | both | channel, event record (payload is JSON-serializable per the event contract of [file 04]) |
| `0x21` | `SUBSCRIBE` | worker → runtime | selector per the event-pattern grammar of [file 04, file 08] |
| `0x30` | `CONTROL` | runtime → peer | `suspend` \| `resume` \| `refresh` \| `set` \| `shutdown` |
| `0x31` / `0x32` | `STATE_SAVE` / `STATE_LOAD` | both | component state dictionaries for snapshot/restore |
| `0x40` | `LOG` | peer → runtime | structured log record |
| `0x41` | `METRIC` | peer → runtime | counter/gauge batch |
| `0x50` | `ERROR` | both | source object, kind, message, traceback digest |
| `0x60` | `HOST_OP` | host-client ↔ `avui-host` | control-plane operation envelope by reference; the operation schema is owned by [file 10] |

The boundary crossed by `VM_FULL`/`VM_DELTA` is the serialized view model — never the widget object and never raw provider records, which may be unbounded and are not serializable safely (AVUI-RUN-021) [DS:ARCH-020]. Every `VM_DELTA` carries `base_revision`; a delta whose base revision does not match the runtime's current revision for that view is discarded and answered with `VM_REQUEST(desync)`, because silent divergence between a worker's model and the displayed content is the worst failure class for a monitoring tool [DS:IPC-020]. Delta operations are `append`, `replace`, `upsert` (keyed), `evict`, `set` (path/value), `index` (sort/filter vector, run-length or delta encoded), and `meta` (counts, staleness, error) [SRC-B §8.4].

Flow control, bounds, and failure handling are normative (AVUI-RUN-022, AVUI-RUN-023):

- **Bounded payloads.** Frames whose declared length exceeds `ipc.max_frame` (default 32 MiB, bounding flags + type + payload per Schema 4.1, so the largest legal payload is `ipc.max_frame - 2` bytes) are rejected and the connection is treated as corrupt, triggering supervised teardown and restart per §4.2.5; an unbounded length read from a pipe is a memory-exhaustion primitive. Payloads above `ipc.compress_threshold` (default 16 KiB) may be zstd-compressed (flag bit 0) when both peers negotiated it; otherwise they are sent raw [DS:IPC-002, DS:IPC-003].
- **Bounded queues and coalescing.** Each direction of a connection has a bounded delivery queue (default 256 messages); coalescing is append-concat for record batches and last-value-wins for scalar updates; a full queue applies backpressure by delaying reads from the transport, and drops, where the message class permits them, are always counted [SRC-B §6.5].
- **Malformed frames.** Undecodable payloads, unknown type codes, payload-schema version mismatches, reserved-flag violations, and CRC mismatches are counted, answered with an `ERROR` frame where the connection is still usable, and never applied to peer state. Unrecoverable framing errors — oversize length, garbage after resynchronization attempt — tear the connection down under supervision; silent divergence is never an accepted outcome [SRC-B §8.3].
- **Serialization safety.** Payloads use schema-constrained MessagePack, CBOR, or JSON only. Pickle, native object graphs, code-carrying formats, and implementation-specific serializations are forbidden on every IPC path, including same-host paths, because such formats turn the pipe into a code-execution channel and preclude future remote workers (AVUI-RUN-019) [DS:IPC-001; SRC-C C-08].

The out-of-process `avui-host` binding mode reuses Schema 4.1 verbatim over stdio or a local socket, with the peer role `host-client` and `HOST_OP` carrying the control-plane operation envelopes defined in [file 10]; `avui-host` then owns the terminal under exactly the same single-writer rules as an in-process runtime (AVUI-RUN-024) [RAT §7]. MCP and AHP wire formats are external protocol formats owned by [file 10] and are not replaced by, translated into, or tunneled through this internal envelope [RAT §6].

**Table 4.4 — Normative requirements: single-writer invariant, concurrency, isolation, and envelope**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-007 | Exactly one runtime context per Application MUST write to the terminal; workers MUST compute, fetch, parse, and supervise subprocesses but MUST NOT draw. | Unit or property test (writer-identity assertion); Specification review | core-1.0 | retained item 14; DS:ARCH-010, DS:ARCH-011; D01:CON-001 |
| AVUI-RUN-008 | The concurrency model MUST be one UI writer plus an explicit runtime queue plus scoped tasks/workers; widget-owned threads performing terminal I/O MUST NOT exist in either implementation. | Specification review; Unit or property test | core-1.0 | [SRC-C C-03]; retained item 14 |
| AVUI-RUN-009 | Cross-context communication with mounted UI state MUST pass through runtime-queue messages; direct mutation of mounted state from worker contexts MUST NOT occur. | Unit or property test (debug-build mutation assertion) | core-1.0 | [SRC-B §2.4 C2]; [SRC-C C-03] |
| AVUI-RUN-010 | Blocking calls MUST NOT execute on the UI-writer context; blocking work MUST run on bounded executors and CPU-heavy work on managed workers or processes. | Performance gate (frame-time watchdog); Unit or property test | core-1.0 | [SRC-B §2.4 C3]; retained item 16 |
| AVUI-RUN-011 | The runtime MUST NOT hold an internal lock across a user-code callback (event handler, lifecycle hook, paint). | Soak, fuzz, or failure-injection run (deadlock injection); Specification review | core-1.0 | [SRC-B §2.4 C4] |
| AVUI-RUN-012 | Signal handlers MUST only set a flag or write a self-pipe byte; all signal handling MUST execute on the runtime queue; on Windows, console input events or polling MUST replace signal-based notification where signals are absent. | Pseudo-terminal test with a VT parser; CI matrix entry | core-1.0 | [SRC-B §2.4 C5]; [SRC-C D-11] |
| AVUI-RUN-013 | Public APIs MUST NOT expose a terminal-capable handle to worker, task, provider, or widget contexts; painting MUST occur only through the bounded Canvas during the frame paint phase. | API surface inspection | core-1.0 | retained item 14; D01:BCK-005 |
| AVUI-RUN-014 | Debug and test builds MUST assert writer-context identity at every backend write and at every queue-mediated mutation of mounted state, and MUST fail loudly with the offending context identity on violation. | Unit or property test (thread/context-identity assertion) | core-1.0 | retained item 14; [SRC-B §2.4 C1]; D01:BCK-006 |
| AVUI-RUN-015 | Process and thread isolation MUST be capability- and policy-driven: the default MUST be an in-process runtime; worker threads, worker processes for untrusted/heavy providers, and per-view isolation for standalone deployments MUST be optional; mandatory process-per-view MUST NOT be required. | Specification review | core-1.0 | [SRC-C C-02, D-08]; AVUI-ARCH-004 |
| AVUI-RUN-016 | First-class isolation boundaries MUST be providers, commands, and plugins; isolation MUST NOT be mandated at window/widget granularity. | Specification review | core-1.0 | [SRC-C C-02] |
| AVUI-RUN-017 | When process isolation is enabled, workers MUST be created with spawn-equivalent semantics, MUST be supervised with heartbeat liveness, parent-death detection, and bounded exponential restart backoff, and a worker death MUST transition the affected view to `UNAVAILABLE` with the last-known view model retained and marked stale. | Soak, fuzz, or failure-injection run (worker kill/`kill -9` matrix) | optional-capability | [SRC-B §8.5]; DS:IPC-030 |
| AVUI-RUN-018 | All optional process-isolation and `avui-host` IPC MUST use the framed envelope of Schema 4.1: 4-byte big-endian length excluding itself, 1-byte flags, 1-byte type, and a bounded versioned payload. | Unit or property test (codec round-trip under arbitrary chunking) | core-1.0 | [SRC-B §8.3]; [RAT §6, §7] |
| AVUI-RUN-019 | IPC payload serialization MUST use schema-constrained MessagePack, CBOR, or JSON; pickle, native object graphs, and code-carrying serialization formats MUST NOT be used on any IPC path. | Specification review; Unit or property test | core-1.0 | DS:IPC-001; [SRC-C C-08] |
| AVUI-RUN-020 | Connection establishment MUST use the `HELLO`/`WELCOME` handshake carrying protocol major.minor; a major mismatch MUST be rejected; a lower minor MUST degrade by disabling negotiated features; every payload family MUST carry a versioned schema identifier. | Unit or property test (version-negotiation corpus) | core-1.0 | DS:IPC-010 |
| AVUI-RUN-021 | The isolation boundary MUST transfer serialized view-model snapshots (`VM_FULL`) and deltas (`VM_DELTA`); every delta MUST carry `base_revision`, and a mismatched delta MUST be discarded and resynchronized via `VM_REQUEST(desync)`. | Unit or property test (desync injection) | optional-capability | DS:ARCH-020; DS:IPC-020 |
| AVUI-RUN-022 | Frames exceeding `ipc.max_frame` (default 32 MiB) MUST be rejected and the connection treated as corrupt; per-direction delivery queues MUST be bounded (default 256 messages) with documented coalescing rules; payload compression above `ipc.compress_threshold` (default 16 KiB) MAY be used when negotiated. | Soak, fuzz, or failure-injection run; Unit or property test | core-1.0 | DS:IPC-002, DS:IPC-003; [SRC-B §6.5] |
| AVUI-RUN-023 | Malformed frames MUST be counted, MUST be answered with an `ERROR` frame where the connection remains usable, and MUST NOT be applied to peer state; unrecoverable framing errors MUST trigger supervised connection teardown. | Soak, fuzz, or failure-injection run (IPC decoder fuzzing) | core-1.0 | [SRC-B §8.3] |
| AVUI-RUN-024 | The out-of-process `avui-host` binding mode MUST use Schema 4.1 over stdio or a local socket with the `host-client` role; MCP and AHP wire formats MUST remain external protocol formats and MUST NOT replace or be tunneled through this envelope. | Binding smoke test; Specification review | optional-capability | [RAT §6, §7]; [SRC-C C-08] |

**Table 4.5 — Normative requirements: backend-boundary runtime obligations**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-BCK-001 | Terminal-mode acquisition and restoration MUST occur only through the Backend interface and only from the single-writer runtime context; no other component MUST acquire or restore terminal modes. | Backend conformance suite; API surface inspection | core-1.0 | DS:ARCH-001; D01:BCK-001 |
| AVUI-BCK-002 | On every exit path the restoration sequence (leave alternate screen, restore input modes, echo, cursor visibility, backend teardown, with a fallback escape reset on failure) MUST be attempted; child-process reaping MUST complete before final terminal restoration. | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-01) | core-1.0 | DS:API-001, DS:API-002; DS:IPC-030 |
| AVUI-BCK-003 | Isolated worker processes MUST have their standard streams redirected away from the terminal, MUST NOT inherit terminal handles, and framework code in workers MUST NOT link or import terminal-backend modules. | Build-target inspection; Delivery-pipeline inspection (import/linkage gate) | optional-capability | DS:ARCH-010, DS:ARCH-011 |

### 4.3 Lifecycle State Machines

#### 4.3.1 Application lifecycle FSM

**FSM: application lifecycle.** Every Application instance implements the eight-state machine below, inherited from the source draft's transition matrix [SRC-A §11.2, App. A.1] and enforced as AVUI-RUN-025 (retained item 11).

| State | Meaning | Permitted next states |
|---|---|---|
| `CREATED` | Object exists; backend not initialized; the widget tree and providers may be constructed and configured. | `VALIDATING`, `FAILED`, `TERMINATED` |
| `VALIDATING` | Configuration, registrations, and tree invariants (IDs, parentage, cycles, property types) are checked outside terminal mode. | `STARTING`, `FAILED`, `TERMINATED` |
| `STARTING` | Restoration hooks installed; backend initialized; capabilities discovered; theme resolved; tree mounts; providers initialize; first frame commits. | `RUNNING`, `STOPPING`, `FAILED` |
| `RUNNING` | Input, events, providers, layout, and rendering are active. | `SUSPENDED`, `STOPPING`, `FAILED` |
| `SUSPENDED` | Terminal ownership and rendering are temporarily paused (§4.1.6). | `RUNNING`, `STOPPING`, `FAILED` |
| `STOPPING` | New work is rejected; tasks and providers are cancelled within grace; unmount and terminal restoration proceed. | `TERMINATED`, `FAILED` |
| `FAILED` | A fatal error was recorded; cleanup obligations still apply. | `STOPPING`, `TERMINATED` |
| `TERMINATED` | Terminal restored; runtime resources released. Absorbing. | — |

Transition guards and rules:

1. `VALIDATING → STARTING` requires that the full validation pipeline of [file 07] completed without errors; no terminal interaction has occurred before this edge.
2. `STARTING → RUNNING` requires a successfully committed first frame; a backend initialization failure transitions to `FAILED`, and restoration is attempted before the error propagates.
3. `RUNNING ⇄ SUSPENDED` uses the managed suspension contract of §4.1.6; resumption always passes through full-frame repair before the application is observable as `RUNNING` again.
4. `STOPPING` is entered from `STARTING`, `RUNNING`, or `SUSPENDED` on a quit command, host request, termination signal, end-of-input, or backend loss; the shutdown reason is recorded immutably at entry.
5. `FAILED` is reachable from every non-terminal state. Normal policy is `FAILED → STOPPING → TERMINATED`; a direct `FAILED → TERMINATED` edge is permitted only when cleanup was already completed or is impossible [SRC-A App. A.1].
6. Repeated stop requests create no new transitions; they add correlated request metadata to the in-flight shutdown.
7. `CREATED → TERMINATED` and `VALIDATING → TERMINATED` abandon the application before terminal acquisition and require no restoration.

Every transition is explicit, observable, and idempotent where repeated cleanup is possible (AVUI-RUN-026): each edge emits an `app.lifecycle.changed` event carrying the source state, target state, reason, and the application's monotonic sequence number, so tests, the inspector, and the audit log of [file 13] observe the same history. An attempted transition that is not in the matrix raises a typed lifecycle error carrying the current state, the attempted operation, and the application identity [SRC-A §11.2]. Cleanup obligations attach to states, not to the path that reached them: entering `STOPPING` always executes §4.3.3's shutdown sequence, and entering `FAILED` never skips cleanup.

#### 4.3.2 View/screen lifecycle FSM

**FSM: view lifecycle (isolation/warmth-enabled).** When view isolation or warmth is enabled, each View implements the six-state machine formalized in the legacy design [SRC-B §3.2.1; DS:WIN-010, DS:WIN-011, DS:WIN-012] and ratified for the isolation-capable profile [RAT §6], enforced as AVUI-RUN-027 (retained item 12).

| State | Rendered? | Receives data updates? | Worker alive? | Can become `ACTIVE`? |
|---|---|---|---|---|
| `ACTIVE` | Yes — it is the displayed view | Yes | Yes (when isolation enabled) | — |
| `AVAILABLE` | No | Yes (kept warm) | Yes | Yes, directly |
| `UNAVAILABLE` | No | No | May be (restarting) | No — two-step via `AVAILABLE` |
| `INACTIVE` | No | No | No (reaped) | No — two-step via `AVAILABLE` (revive) |
| `WIP` | No | Yes | Yes | No — not until work completes |
| `TERMINATED` | No | No | No | Absorbing |

Transition legality (rows are sources, columns are targets; `—` is illegal):

| From \ To | ACTIVE | AVAILABLE | UNAVAILABLE | INACTIVE | WIP | TERMINATED |
|---|---|---|---|---|---|---|
| `ACTIVE` | — | ✔ deactivate | ✔ | ✔ | ✔ | ✔ |
| `AVAILABLE` | ✔ activate | — | ✔ | ✔ | ✔ | ✔ |
| `UNAVAILABLE` | — | ✔ enable | — | ✔ | ✔ | ✔ |
| `INACTIVE` | — | ✔ revive | ✔ | — | ✔ | ✔ |
| `WIP` | — | ✔ complete | ✔ fail | — | — | ✔ |
| `TERMINATED` | — | — | — | — | — | — |

Four invariants accompany the matrix:

1. **Two-step activation.** `UNAVAILABLE` and `INACTIVE` never transition directly to `ACTIVE`; the view first becomes `AVAILABLE`, which spawns or rewarms the worker and restarts data flow, and only then may be displayed. This prevents flashing an empty or stale view.
2. **Guarded `WIP`.** Entering `WIP` records the reason and a deadline; exceeding `view.wip_timeout` (default 60 s) transitions the view to `UNAVAILABLE` and emits `view.wip.timeout`.
3. **Single active view and atomic switch.** Exactly zero or one view is `ACTIVE` at any time within a presentation scope; activating view B while A is active is atomic — A transitions to `AVAILABLE`, B to `ACTIVE`, and a single full-damage repaint commits the switch. Switching should preserve per-view focus, scroll offsets, selections, and filter state (AVUI-RUN-043), which live in the runtime-side view model and therefore survive worker reaping [DS:WIN-012].
4. **End-of-frame removal.** `TERMINATED` is absorbing; the view is removed from the registry at the end of the current frame, never mid-frame, consistent with the frame-phase discipline of [file 04].

Emitted events follow the `view.*` namespace: `view.activated`, `view.deactivated`, `view.available`, `view.unavailable`, `view.revived`, `view.wip.timeout`, `view.worker.died`, and `view.terminated`, each carrying view identity, reason, and sequence number. In addition, every view-lifecycle transition emits a canonical `view.state.changed` event carrying view identity, source state, target state, reason, and the application's monotonic sequence number; it is the sole transition signal for edges into `INACTIVE` and `WIP`, which have no dedicated named event (AVUI-RUN-027). State fields in all of these payloads carry the uppercase state names of the two machines above. (The legacy drafts emitted these under the `screen.*` namespace [SRC-B §7.1.1]; the canonical term is View per [file 02, §3.1.2].)

**Simplified in-process machine.** A pure in-process deployment — the default topology of §4.2.5 — uses the ratified three-state equivalent `ACTIVE`, `INACTIVE`, `TERMINATED` (AVUI-RUN-028) [RAT §6]. The warmth and failure distinctions of the full machine are inexpressible without workers, so they collapse onto the simplified states plus the orthogonal widget-level availability dimension of [file 02, §3.4.1]:

| Full-machine state | In-process equivalent | Mapping rationale |
|---|---|---|
| `ACTIVE` | `ACTIVE` | The displayed view. |
| `AVAILABLE` | `INACTIVE` | Without workers there is no warm/cold cost distinction; in-process views are always warm. |
| `UNAVAILABLE` | `INACTIVE` + availability `UNAVAILABLE`/`ERROR` | Failure is presented through the orthogonal availability dimension and its stale/error decorations. |
| `INACTIVE` | `INACTIVE` | No data updates while not active; providers on non-active views are suspended per [file 06]. |
| `WIP` | `INACTIVE` + availability `LOADING` | Guarded work-in-progress collapses to the loading presentation with the same timeout diagnostic. |
| `TERMINATED` | `TERMINATED` | Absorbing; end-of-frame removal is unchanged. |

The single-active-view and atomic-switch invariants apply identically in both machines; the two-step activation rule has no in-process counterpart because activation requires no rewarming.

#### 4.3.3 Startup and shutdown ordering

Startup executes in a fixed order (AVUI-RUN-029) [SRC-A §11.3; DS:CFG-050]. Steps 1–3 complete entirely outside terminal mode:

1. Parse and validate configuration; accumulate all errors with source locations.
2. Resolve registrations, dependencies, action names, and provider definitions.
3. Construct the application graph and verify IDs, parentage, cycles, and property types.
4. Install the process-level restoration hooks scoped to this run.
5. Acquire terminal mode and initialize the Backend; discover the capability profile.
6. Select fallbacks and resolve the initial Theme against capabilities.
7. Mount the root tree in deterministic pre-order.
8. Initialize providers and bindings; providers perform no backend calls.
9. Establish initial focus per the focus policy of [file 04].
10. Measure, arrange, paint, and commit the first frame.
11. Enter the event-processing loop.

If startup fails at or after step 5, terminal restoration is attempted before the failure propagates or is reported (AVUI-BCK-002). Validation before terminal mode is what makes `--check` and `validate` side-effect-free CLI operations [file 07].

Shutdown begins when a quit command, host API call, termination signal, end-of-input, fatal error, or backend failure requests it, and executes in a fixed order (AVUI-RUN-030) [SRC-A §11.5; DS:IPC-030]:

1. Record an immutable shutdown reason.
2. Reject new non-essential tasks and provider subscriptions at the runtime queue (§4.4.1).
3. Dispatch cancellable shutdown-request events where policy permits.
4. Cancel and await managed provider and worker tasks within the configured grace limits; where process isolation is enabled, send `CONTROL(shutdown)`, allow workers to exit, join up to the shutdown grace (default 3 s), then terminate, then kill after a further grace.
5. Unmount overlays and the root tree in reverse deterministic order.
6. Flush required diagnostics and persistence checkpoints.
7. Restore terminal modes, cursor, colors, keypad, paste, mouse, and signal handling — after child reaping, so a dying child cannot write post-restore.
8. Mark the application `TERMINATED`.
9. Return or raise according to the configured exit policy.

Cleanup errors are aggregated, never fatal to the rest of the sequence (AVUI-RUN-031; retained item 22): a failing unmount hook, provider stop, or persistence flush is recorded with structured context and cleanup proceeds; terminal restoration is attempted even when earlier steps failed; the aggregated error set is reported after restoration.

Interrupt policy is fixed by ratification [RAT §6] and realized here as shutdown initiation (AVUI-RUN-032): by default, a first Ctrl+C interrupts the current agent turn or foreground command, and a second press within one second opens a force-quit confirmation. The policy is configurable per application, and terminal `SIGINT` handling — like every signal — passes through the flag/self-pipe rule of AVUI-RUN-012, so an interrupt never corrupts rendering.

**Table 4.6 — Normative requirements: lifecycle state machines and ordering**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-025 | The Application lifecycle MUST implement the states and transition matrix of §4.3.1; an attempted transition outside the matrix MUST raise a typed error carrying the current state, the attempted operation, and the application identity. | Unit or property test (FSM transition corpus) | core-1.0 | retained item 11; [SRC-A §11.2, App. A.1] |
| AVUI-RUN-026 | Every lifecycle transition MUST emit an observable `app.lifecycle.changed` event carrying source state, target state, reason, and sequence number; repeated stop requests MUST NOT create new transitions, and cleanup-reachable transitions MUST be idempotent. | Unit or property test | core-1.0 | retained item 11; [SRC-A §11.2] |
| AVUI-RUN-027 | When view isolation or warmth is enabled, each View MUST implement the six-state machine and transition matrix of §4.3.2, including two-step activation via `AVAILABLE`, guarded `WIP` with reason and deadline (default 60 s timeout to `UNAVAILABLE` plus `view.wip.timeout`), the zero-or-one `ACTIVE` invariant, atomic activation switching with a single full-damage repaint, and end-of-frame removal from the registry. Every view-lifecycle transition MUST emit a canonical `view.state.changed` event carrying view identity, source state, target state, reason, and sequence number, including transitions into `INACTIVE` and `WIP`. | Unit or property test (FSM corpus); Headless golden display-list test (atomic switch) | optional-capability | retained item 12; DS:WIN-010, DS:WIN-011, DS:WIN-012; [RAT §6] |
| AVUI-RUN-028 | Pure in-process deployments MUST use the simplified view lifecycle `ACTIVE`, `INACTIVE`, `TERMINATED` with the state mapping of §4.3.2; the full six-state machine MUST NOT be required in-process. | Unit or property test | core-1.0 | [RAT §6]; retained item 12 |
| AVUI-RUN-029 | Startup MUST follow the ordering of §4.3.3: configuration validation and graph construction MUST complete before terminal-mode acquisition, and a failure after acquisition MUST attempt terminal restoration before the failure propagates. | Acceptance scenario run (AC-01); Unit or property test | core-1.0 | retained items 6, 9; [SRC-A §11.3]; DS:CFG-050 |
| AVUI-RUN-030 | Shutdown MUST follow the ordering of §4.3.3: immutable shutdown reason; rejection of new work; cancellable shutdown events; cancel/await of providers and workers within grace; reverse-order unmount; diagnostics/persistence flush; terminal restoration after child reaping; termination marker; configured exit policy. | Acceptance scenario run; Unit or property test | core-1.0 | retained item 22 (partial); [SRC-A §11.5]; DS:IPC-030 |
| AVUI-RUN-031 | Cleanup errors MUST be aggregated and MUST NOT stop cleanup at the first failure; terminal restoration MUST be attempted even when unmount hooks, providers, or persistence fail; the aggregated error set MUST be reported after restoration. | Soak, fuzz, or failure-injection run (cleanup-failure matrix) | core-1.0 | retained item 22; [SRC-A §11.5] |
| AVUI-RUN-032 | The default interrupt policy MUST be: a first Ctrl+C interrupts the current agent turn or foreground command, and a second press within one second opens a force-quit confirmation; the policy MUST be configurable, and `SIGINT` handling MUST pass through the runtime queue so that an interrupt never corrupts rendering. | Acceptance scenario run; Pseudo-terminal test with a VT parser | staged-1.0 | [RAT §6] |
| AVUI-RUN-043 | View activation switches SHOULD preserve per-view focus, scroll offsets, selections, and filter state by holding that state in the runtime-side view model rather than in a worker, so the state survives view switches and, where isolation is enabled, worker reaping. | Unit or property test (switch-preservation and worker-reaping cases) | core-1.0 | retained item 12; DS:WIN-012 |
| AVUI-RUN-047 | Activating a view mode MUST be one transaction: exactly one deactivation/activation event pair, focus scopes suspended and restored around the switch, damage coalesced to a single frame, zero-or-one active-View invariant preserved. | Headless golden display-list test | core-1.0 | D-34; 02/27a, 02/27d; RUN-043 ●; `focus/manager.py:611-617`; ratified from DESIGN 15 (2026-12-14) |

### 4.4 Runtime Queue, Scheduling, and Tasks

#### 4.4.1 The central runtime queue

Every external input, provider result, timer expiry, lifecycle request, and cross-context message enters the Application through one central runtime queue (AVUI-RUN-033; retained item 13) [SRC-A §15.9, §21.9]. Each accepted message receives a monotonic sequence number from the Application's sequence domain — the same domain that numbers event records per the normalized event schema of [file 04] — so diagnostics, record/replay, and the audit log share one total order. The queue is bounded in capacity, safe to post to from any worker context (AVUI-RUN-034), and preemptible only by explicit lane policy: the default ordering is FIFO by acceptance order within a lane, and lifecycle/shutdown messages preempt ordinary work only as Table 4.7 specifies [SRC-A §15.9].

**Table 4.7 — Runtime queue policy (lanes, bounds, coalescing, overflow, counters)**

| Lane | Contents | Preemption | Default capacity | Coalescing key | Overflow policy | Exposed counters |
|---|---|---|---|---|---|---|
| 0 — lifecycle/shutdown | quit, suspend/resume, shutdown requests, signal-derived requests, fatal-error notifications | Always drained first; preempts all other lanes between messages | 63 + 1 reserved emergency slot | lifecycle intents coalesce: duplicate quit/suspend/resume/shutdown requests merge into the in-flight request with added metadata | Never dropped and the poster never blocks: coalescing absorbs duplicates first; a full lane collapses further lifecycle posts into the in-flight lifecycle action, counting `overflow_collapsed` and emitting a `runtime.queue.overflow` diagnostic naming lane 0 and the collapsed intent; the reserved emergency slot always admits the terminal-restoration/final-shutdown request, so restoration and shutdown can never be starved out by a full lane | `accepted`, `coalesced`, `overflow_collapsed` |
| 1 — input | key, text, paste, pointer, resize | Drained before lanes 2–4 in every cycle | 256 | resize events by target; pointer-motion by pointer path | Non-coalescible overflow applies backpressure to the decoder; coalescible classes drop-oldest with counting | `accepted`, `coalesced`, `dropped` |
| 2 — provider/data | provider samples, binding updates, worker view-model arrivals | Normal | 1024 | `(provider, binding)` latest-value-wins for scalars; append-concat for record batches | Drop-oldest for coalescible classes; every drop counted and surfaced (silent data loss is forbidden) | `accepted`, `coalesced`, `dropped` |
| 3 — timers/scheduled | timer expiries, debounce/throttle firings, animation ticks | Normal | 512 | timer id — repeated expiries of one timer coalesce per the missed-tick policy (§4.4.4) | Coalesce by timer id; never an unbounded backlog | `accepted`, `coalesced`, `missed` |
| 4 — internal/render | invalidation notices, layout/style recomputation requests, frame scheduling | Normal; consumed by the frame pipeline of [file 04] | 512 | invalidation class + target region (damage already coalesces geometrically) | Coalesce; never drop semantically distinct commands | `accepted`, `coalesced` |

Posting during shutdown admission (step 2 of §4.3.3) is rejected for lanes 1–4 and accepted only for lane 0. All counters feed the runtime diagnostics interface (§4.5) and the observability layer of [file 13].

#### 4.4.2 Scoped tasks, timers, and subscriptions

Every task, timer, and subscription created through the framework belongs to exactly one lifecycle scope — application, view, widget, provider, or command (AVUI-RUN-035; retained items 15 and 17) [SRC-A §21]. Scopes nest: a widget scope is a child of its view scope, which is a child of the application scope. Cancellation of a scope propagates deterministically to everything it owns and to all child scopes, first cancelling children, then owned tasks, timers, and subscriptions, then running the scope's cleanup. This is the structured-concurrency contract; both language realizations provide scoped-ownership equivalents — task groups and async context managers in Python, scoped handles and stop tokens in C++ — specified in [file 11] and [file 12].

Cancellation is distinct from failure (AVUI-RUN-036): a cancelled task is not an error, does not trip error boundaries, and reports `cancelled` in diagnostics; a failing task reports its structured error context. Cancellation is cooperative with a bounded grace period — the task observes its cancellation token at defined points — after which the scope forcibly tears down the artifact (thread-pool abandonment with leak accounting, process-group termination for worker processes). Async lifecycle hooks participate: they are cancellable, and their cancellation never blocks terminal restoration [SRC-A §13.4].

#### 4.4.3 Scope/cancellation matrix

**Table 4.8 — Scope ownership and cancellation matrix**

| Scope | Owns | Cancellation of the scope tears down | Typical trigger |
|---|---|---|---|
| Application | Application-level tasks and timers; global subscriptions and channels; the provider manager; all child scopes; the runtime queue itself | All child scopes in tree order; remaining lane 1–4 messages are drained or dropped per policy; diagnostics flushed | `app.quit`, signal, host shutdown, fatal error |
| View | View-scoped tasks/timers; view-level subscriptions; the view's provider bindings while the view is warm; all widget child scopes | Widget scopes; view timers; pending view-targeted queue messages (coalescible classes dropped, counted) | View termination, view switch policy, worker death (isolation enabled) |
| Widget | Widget-created tasks, timers, subscriptions; pending async lifecycle hooks | Exactly those artifacts; nothing outside the widget | Unmount, disposal, reparenting policy |
| Provider | Fetch/poll loops; child process supervision; parser pipelines; upstream subscriptions | In-flight runs (process-group kill with grace for command providers); retry/backoff state reset | Provider stop, view deactivation policy, binding removal, shutdown |
| Command | The command invocation's async handler, its progress reporting, its cancellation token | The handler and its subtasks; partial effects governed by the command's declared idempotency in [file 04, file 09] | Ctrl+C interrupt policy (§4.3.3), caller cancellation, scope teardown |

Two consequences are normative in prose. First, no artifact outlives its scope: a widget that is unmounted leaves no running timers, no live subscriptions, and no queued work that can still mutate it — this is the mechanism that backs the deterministic focus-relocation and no-dangling-focus guarantee of the focus contract owned by [file 04] (removing a subtree never leaves dangling focus), and the no-dangling-state consequence of the mutation rules of [file 02, §3.4.3]. Second, cancellation never crosses upward: cancelling a widget scope never cancels its view; only the application scope's cancellation is total.

#### 4.4.4 Time rules

Scheduling uses monotonic clocks exclusively (AVUI-RUN-037; retained item 18): timer heaps, intervals, timeouts, debounce windows, and heartbeat periods are computed from a monotonic source, and wall-clock scheduling is forbidden because clock adjustments would otherwise replay or skip work [DS:DATA-030]. Wall-clock timestamps appear only in display and logging. Tests inject deterministic virtual time through the headless Backend's fake clock, so every timer-driven behavior — marquee speed, debounce windows, heartbeat misses, retry backoff — is reproducible under the conformance suite [SRC-A §9.4; DS:TEST-010].

Timer hygiene rules are fixed (AVUI-RUN-038; retained item 19):

- **Debounce/throttle helpers** are framework-provided with explicit leading/trailing-edge policy, so widget authors never hand-roll timers.
- **Missed-tick policy.** A timer that falls behind skips or coalesces missed firings per its declaration; the runtime never replays an unbounded tick backlog. Animation-style invalidators (for example a marquee) declare exact invalidation rates and pause when their view is not active, per the widget contract of [file 05].
- **Resize-storm coalescing.** Rapid resize notifications coalesce with a debounce (default 120 ms); after the storm settles, exactly one full-damage, fully correct frame is committed [DS:RENDER-040]. The resize path's signal/self-pipe and Windows console-event mechanics are backend matters owned by [file 04].

#### 4.4.5 Fairness

The queue's drain discipline guarantees that no message class can starve another (AVUI-RUN-039; retained item 20): each drain cycle processes a bounded batch of at most 256 messages in total, drains lane 0 completely, then rotates through lanes 1–4 in weighted order with per-lane batch caps (defaults: lane 1 — 64, lane 2 — 128, lane 3 — 32, lane 4 — 64 messages per cycle; all caps configurable within the declared bounds of Table 4.7). A provider flood therefore consumes at most its lane's batch share per cycle and can never delay input handling or shutdown admission beyond one batch quantum [D01:EVT-019, D01:CON-012; DS:DATA-040]. This is exercised by the input/provider/resize flood acceptance scenario (AC-11 in [file 15]) and by the soak harness, which asserts responsive input and clean shutdown under a sustained firehose.

Fairness extends off the queue (AVUI-RUN-040; retained item 16): blocking work runs on bounded executors whose submission queues are themselves bounded — a full submission queue skips the submission and counts it, never blocks the poster and never grows unboundedly (default pool bound `min(32, 2 × CPUs)` inherited from the legacy scheduler [DS:DATA-031]) — and CPU-heavy work runs on managed workers or processes under the supervision rules of §4.2.5. The UI-writer context never waits on either.

**Table 4.9 — Normative requirements: queue, tasks, time, and fairness**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-033 | The central runtime queue MUST assign monotonic sequence numbers from the Application's sequence domain, MUST be bounded in capacity, MUST provide the priority lanes of Table 4.7 with lifecycle/shutdown preemption, MUST support coalescing keys, and MUST enforce the documented drop/backpressure policy with exposed counters. | Unit or property test (ordering, coalescing, bound enforcement) | core-1.0 | retained item 13; D01:EVT-017, D01:EVT-018, D01:EVT-020 |
| AVUI-RUN-034 | Posting to the runtime queue MUST be safe from any worker context; acceptance order MUST define sequence numbers; preemption MUST occur only per the lane policy of Table 4.7. | Unit or property test (concurrent posting) | core-1.0 | retained item 13; [SRC-A §15.9] |
| AVUI-RUN-035 | Every task, timer, and subscription MUST belong to exactly one scope (application, view, widget, provider, or command); cancellation of a scope MUST propagate to all owned artifacts and child scopes in the order of §4.4.2; no artifact MUST outlive its scope. | Unit or property test (scope-teardown accounting) | core-1.0 | retained items 15, 17; [SRC-A §21] |
| AVUI-RUN-036 | Cancellation MUST be reported distinctly from failure; cancellation MUST be cooperative with a bounded grace period before forced teardown; cancelling a scope MUST NOT cancel its parent scope. | Unit or property test | core-1.0 | retained item 15; [SRC-A §21] |
| AVUI-RUN-037 | Scheduling MUST use monotonic clocks exclusively; wall-clock scheduling of timers, intervals, timeouts, and backoffs MUST NOT occur; the test harness MUST be able to inject deterministic virtual time for all scheduling. | Unit or property test (virtual-time conformance) | core-1.0 | retained item 18; DS:DATA-030; DS:TEST-010 |
| AVUI-RUN-038 | The runtime MUST provide debounce/throttle helpers with explicit edge policy; missed timer ticks MUST be skipped or coalesced and MUST NOT be replayed as an unbounded backlog; resize notifications MUST be coalesced (default 120 ms debounce) with exactly one full correct frame committed after settle. | Unit or property test; Pseudo-terminal test with a VT parser (resize storm) | core-1.0 | retained item 19; DS:RENDER-040 |
| AVUI-RUN-039 | Provider floods MUST NOT starve input handling or shutdown: each drain cycle MUST process a bounded batch with the lane ordering and per-lane batch caps of §4.4.5. | Soak, fuzz, or failure-injection run (firehose scenario); Acceptance scenario run (AC-11) | core-1.0 | retained item 20; D01:EVT-019, D01:CON-012; DS:DATA-040 |
| AVUI-RUN-040 | Blocking work MUST run on bounded executors with bounded submission queues whose overflow skips and counts; CPU-heavy work MUST run on managed workers or processes; the UI-writer context MUST NOT wait on either. | Performance gate; Unit or property test | core-1.0 | retained item 16; DS:DATA-031; [SRC-B §2.4 C3] |

### 4.5 Runtime Diagnostics Interface

#### 4.5.1 Machine-readable and human-readable diagnostics

The runtime exposes its internal state to operators and tooling in two equivalent presentations (AVUI-RUN-041; retained item 10): human-readable diagnostics for interactive use, and machine-readable output (`--format json`) for the CLI surfaces that report runtime state — `inspect`, `doctor`, record/replay metadata — per the CLI staging ratification [RAT §9]. The runtime state feed is not a bolt-on: the same structures that drive the debug overlay drive the CLI output, and the debug overlay itself is an ordinary high-z Overlay built only from the public API, which is the framework's dogfooding proof [DS:OBS-020].

The runtime exposes, at minimum, the following to the observability layer owned by [file 13] (AVUI-RUN-042): queue depth and per-lane counters of Table 4.7 (`accepted`, `coalesced`, `dropped`, `missed`, `overflow_collapsed`); task and timer counts per scope; the Application lifecycle state and per-view lifecycle state with transition history; provider states and restart counts; worker health where isolation is enabled (heartbeat age, restart count, backoff state); frame statistics (frame count, frame time, damage-rect count, cells written); and the shutdown reason once stopping begins. Machine-readable output is schema-versioned so that tooling and the record/replay mechanism of [file 13] can depend on it across releases.

**Table 4.10 — Normative requirements: runtime diagnostics**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-041 | Runtime diagnostics MUST be available in machine-readable form (`--format json`) alongside human-readable output for every CLI surface that reports runtime state, including queue depth, task counts, and lifecycle states. | Acceptance scenario run (CLI); Schema validation test | core-1.0 | retained item 10; [RAT §9] |
| AVUI-RUN-042 | The runtime MUST expose queue depth and per-lane counters, task and timer counts per scope, Application and per-view lifecycle state, provider states, worker health where isolation is enabled, frame statistics, and the shutdown reason to the observability layer of [file 13]; machine-readable output MUST be schema-versioned. | Specification review; Unit or property test | core-1.0 | retained item 10; DS:OBS-020 |
| AVUI-RUN-055 | The `avui.runtime.diagnostics/v1` adapter MUST gain a worker census: per facility the config bounds and counters, plus live per-worker {id, name, group, state} projections capped at a documented census bound with visible truncation; the adapter MUST remain byte-identical across runtimes and MUST NOT expose payload values or foreign exception text. | API surface inspection; Conformance parity suite | core-1.0 | D-34; RUN-041/042 ●; 02/30; `worker_supervisor.hpp:113` inspect precedent; `docs/python_workers.md` (no-payload counters); DP-07; ratified from DESIGN 17 (2026-12-13) |

### 4.6 Scoped Worker Facilities

#### 4.6.1 Worker handles, lifecycle records, groups, and cancellation

The scoped worker facilities extend the scoped-task machinery of §4.4.2 with per-call handles: submissions return awaitable `WorkerHandle` objects (Python) and `WidgetWorkerFacility`/`ThreadExecutor` submission handles (C++) exposing identity, group, state, and cooperative cancellation over the monotonic lifecycle PENDING→RUNNING→{COMPLETED, FAILED, CANCELLED, ABANDONED}; lifecycle transitions surface as bounded, structured observer records posted on runtime queue lanes — never invoked inline from worker threads — and group exclusivity plus public cancellation addressability close the loop back into the scope/cancellation matrix of Table 4.8 and the diagnostics census of §4.5.1. (Ratified from DESIGN 17, D-34, 2026-12-13.)

**Table 4.11 — Normative requirements: scoped worker facilities**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-048 | The scoped worker facilities MUST expose per-call handles: Python `start_blocking`/`start_cpu` return an awaitable `WorkerHandle` whose awaited value equals today's `run_blocking`/`run_cpu` result, carrying `id`/`name`/`group`/`state`/`done`/`exception_kind` over the monotonic lifecycle PENDING→RUNNING→{COMPLETED, FAILED, CANCELLED, ABANDONED}; late results after cancellation MUST be counted and discarded, never delivered; C++ MUST reach the same surface via `WidgetWorkerFacility` handles plus a new `ThreadExecutor` submission handle with queued-cancel; `run_blocking`/`run_cpu` value-returning forms MUST remain unchanged. | API surface inspection; Unit or property test | core-1.0 | D-34; 02/30; t/12 §2 (Worker/WorkerState); RUN-040 ●, WID-034 ●; `workers.py:127`, `widget_worker.hpp:109-137`, `executor.py:53-68` vs `executor.hpp:52`; ADR-0009; ratified from DESIGN 17 (2026-12-13) |
| AVUI-RUN-049 | Worker lifecycle transitions MUST be observable as structured records on a bounded observer channel — one record per transition with worker id, name, group, scope kind/name, prior and new state, and exception kind (type only, never message or traceback); records MUST be bounded per application with visible overflow and MUST NOT carry result payloads; observers MUST be posted on runtime queue lanes, never invoked inline from worker threads. | Specification review; Unit or property test | core-1.0 | D-34; 02/30; t/12 §2 (StateChanged); RUN-042 ●; DP-06; provider `worker_*` counters precedent (`api_surface.json:2378-2420`); ratified from DESIGN 17 (2026-12-13) |
| AVUI-RUN-050 | Worker submissions MUST accept a scope-local `group` name and an explicit `exclusive` flag: an exclusive submission MUST remove still-queued same-group predecessors of the same scope (recorded CANCELLED) and request cooperative cancellation of running ones; exclusivity MUST NOT cross scope boundaries; no entry point MAY default exclusivity differently from another (textual's `add_worker`/`run_worker` asymmetry is the recorded counter-example). | Unit or property test; Specification review | core-1.0 | D-34; 02/30; t/12 §2; RUN-035/036 ●; p/05 abort-on-change precedent; NEXT `wairu-participant-controls.md`; ratified from DESIGN 17 (2026-12-13) |
| AVUI-RUN-053 | Cancellation MUST be publicly addressable: `WorkerHandle.cancel()` MUST remove queued work immediately and request cooperative cancellation of running work, be idempotent, and return whether this call ended the work; `cancel_group(group)` MUST apply the same semantics to every same-group member of the calling scope, returning a count with no error for unknown/empty groups; handles of foreign scopes MUST be refused with a typed record, never silently missed. | API surface inspection; Unit or property test | core-1.0 | D-34; 02/30; t/12 §5 (cancel_group/cancel_node); RUN-035/036 ●; NEXT `wairu-participant-controls.md:29`, `wairu-coordination-views.md:26`; ADR-0009; ratified from DESIGN 17 (2026-12-13) |
| AVUI-RUN-051 | A running worker MUST be able to report scalar progress (completed, optional total) through its handle; delivery MUST be one latest-value-coalesced message per worker on the runtime queue's provider lane, bounded by that lane's capacity with counted rejection; a rejected or coalesced report MUST NOT raise inside the worker; the progress surface MUST NOT carry payloads beyond the scalar pair plus bounded fixed labels; the UI MUST NOT poll workers to obtain progress. | Headless golden display-list test; Unit or property test | core-1.0 | D-34; 02/30; t/12 §3 (pull-only upstream); r/05 §track, p/05 (bounded bridge, single-flight, ~3 Hz — adopted disciplines); DP-05; NEXT `wairu-participant-controls.md:17,32`; planned Part 16 consumer; ratified from DESIGN 17 (2026-12-14) |
| AVUI-RUN-052 | Worker submissions MUST accept an optional per-call `deadline_ms` (explicit 0 = no deadline; 0 < deadline_ms ≤ 600,000) measured on the runtime monotonic/virtual clock; expiry MUST produce a cooperative cancel request plus a typed retry-safe `runtime.worker_deadline_exceeded` record, then the existing grace/abandoned policy; entered user code MUST never be force-stopped; deadlines MUST be fake-clock replayable in both runtimes. | Unit or property test; Headless golden display-list test | core-1.0 | D-34; 02/30; t/12 §7 (no upstream timeouts — native addition); RUN-037 ●; landed 30 s widget-worker completion timeout (`widget_worker.hpp:30`); DP-06; ratified from DESIGN 17 (2026-12-14) |
| AVUI-RUN-054 | Submitting blocking or CPU work from inside a worker thread MUST fail with the structured writer-context record (`runtime.writer_context_violation`) instead of self-waiting; this landed guard is formalized by this row (ADR-0009 route) and MUST be covered by an explicit deadlock-regression test in both runtimes. | Unit or property test; Traceability-matrix audit | core-1.0 | D-34; ADR-0009; `workers.py:207-212`, `asyncio_runtime.py:127-153`; t/12 §7 (DeadlockError precedent); ratified from DESIGN 17 (2026-12-14) |
| AVUI-RUN-056 | The C++ application worker surface MUST remain the three landed facilities — bounded `ThreadExecutor`, handle-bearing `WidgetWorkerFacility`, supervising `ViewWorkerSupervisor` — plus this part's handle extensions; C++ MUST NOT gain coroutine workers or an await-style facade; the Python/C++ pool-default divergence (`min(32, CPU+4)` vs `min(32, 2×CPU)`) MUST be recorded in the declared-difference register with both bounds intact. | Specification review; Traceability-matrix audit | core-1.0 | D-34; D-31; invariant 10; RUN-017/040 ●, WID-034 ●; `executor.py:20-23` vs `executor.hpp:26-28`; ADR-0009; ratified from DESIGN 17 (2026-12-14) |
| AVUI-RUN-057 | Every upstream concurrency discipline this part touches MUST carry an explicit adopt/decline record (AVUI-DOC-018): ADOPT bounded worker→async bridges, single-flight refresh with throttle, latest-value progress coalescing, abort-on-change, pull-only result readability, scope-filtered group cancel; DECLINE thread-based refresh/flush loops, silent write-thread death, app-death on worker failure, teardown-time exception swallowing, unbounded submission queues. | Specification review; Traceability-matrix audit | core-1.0 | D-34; AVUI-DOC-017/018 ●; r/05, p/02, p/05, t/12; DP-02/03/04; comparison/00 §4/§7; ratified from DESIGN 17 (2026-12-14) |
| AVUI-RUN-058 | The managed runtime MUST own its event loop: ptk-`inputhook`-style foreign event-loop trampolining MUST NOT be added to the managed asyncio runtime; embedders needing a foreign loop MUST use the host-embedding mode or `suspend_for`; the decline MUST be recorded with the embedding pointer, and the RUN-024 row tension MUST be referenced, not reopened, by this row. | Specification review; Traceability-matrix audit | core-1.0 | D-34; p/02 (inputhook); RUN-006 ●, RUN-024 ● (row tension — Part 00); API-001/002 ●; DP-04; ratified from DESIGN 17 (2026-12-14) |

#### 4.6.2 Worker progress, per-call deadlines, and the Phase-A formalizations

Running workers report scalar progress through their handles — one latest-value-coalesced provider-lane message per worker, bounded by lane capacity with counted rejection, never raising inside the worker, never polled by the UI (AVUI-RUN-051) — and submissions accept an optional per-call `deadline_ms` measured on the monotonic/virtual clock whose expiry is a cooperative cancel plus a typed, retry-safe `runtime.worker_deadline_exceeded` record followed by the existing grace/abandoned policy (AVUI-RUN-052). Four Phase-A formalizations close the part's register: the landed writer-context self-submission guard (AVUI-RUN-054), the C++ three-facility surface constraint with the pool-default declared difference (AVUI-RUN-056), the upstream adopt/decline register for every concurrency discipline this part touches (AVUI-RUN-057), and the foreign-event-loop decline (AVUI-RUN-058). (Ratified from DESIGN 17, D-34, 2026-12-14.)

### 4.7 The Public Scheduling Facade and the Transition Engine

The scheduling machinery of §4.4.2 and §4.4.4 — the monotonic virtual clock, the runtime queue's timer lane, and scope teardown — is exposed publicly as a scheduling facade: `call_later`/`call_at`/`call_every` return opaque `TimerHandle`s with idempotent cancel, scope-bound ownership, visible per-scope overflow, and re-phasing (never bursting) of missed interval ticks; all timers are virtual-clock-able and joined at teardown (AVUI-RUN-044). The scheduler also drives a transition engine: frozen `TransitionSpec`s, `TransitionHandle`s with idempotent cancel, a shared byte-stable easing corpus, ticks admitted as explicit frame inputs on the injected Clock only, completion callbacks that always fire, and a bounded concurrent-transition ceiling with visible overflow (AVUI-RUN-045). Transition motion degrades across NONE/BASIC/FULL levels driven by `Scheduler.set_reduced_motion` and the reduced-motion preference of [file 14] (AVUI-A11Y-006): the level gates interpolation only; terminal state and completion callbacks are level-independent, and time-varying decorative styles ride BASIC (AVUI-RUN-046). (Ratified from DESIGN 15, D-34, 2026-12-14.)

**Table 4.12 — Normative requirements: public scheduling facade and transition engine**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-RUN-044 | The Application MUST expose a public scheduling facade — `call_later`/`call_at`/`call_every` returning opaque `TimerHandle`s with idempotent cancel, scope-bound ownership, visible per-scope overflow, and re-phasing (never bursting) of missed interval ticks. All timers MUST be virtual-clock-able and joined at teardown. | API surface inspection; Headless golden display-list test | core-1.0 | D-34; 02/31; t/01; RUN-007…016, 033…040 ●; `runtime/scheduler.py:189-217`, `_application.py:897`; ratified from DESIGN 15 (2026-12-14) |
| AVUI-RUN-045 | The runtime MUST provide a scheduler-driven transition engine: frozen `TransitionSpec`, `TransitionHandle` with idempotent cancel, a shared byte-stable easing corpus mirroring textual's 33 easings, ticks admitted as explicit frame inputs on the injected Clock only, completion callbacks that always fire, and a bounded concurrent-transition ceiling with visible overflow. | Headless golden display-list test; Conformance parity suite | core-1.0 | D-34; 02/32b (priority 14); t/11; RUN-007…016 ●; DP-03; ratified from DESIGN 15 (2026-12-14) |
| AVUI-RUN-046 | Transition motion MUST degrade across NONE/BASIC/FULL levels driven by `Scheduler.set_reduced_motion` and AVUI-A11Y-006: the level gates interpolation only; terminal state and completion callbacks are level-independent; time-varying decorative styles ride BASIC. | Headless golden display-list test | core-1.0 | D-34; t/11; A11Y-001…007 ●; `runtime/scheduler.py` reduced-motion hook; ratified from DESIGN 15 (2026-12-14) |

### 4.8 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 4 per outline §4 and ratifications: execution-mode matrix; single-writer invariant with two-layer enforcement; language-neutral concurrency rule; policy-driven isolation; corrected shared framed-envelope wire schema (Schema 4.1, Table 4.3); application lifecycle FSM and both view lifecycle machines with mapping table; startup/shutdown ordering with aggregated cleanup; runtime queue policy, scope/cancellation matrix, time rules, and fairness; runtime diagnostics interface. | AVUI-RUN-001…042, AVUI-BCK-001…003 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: Schema 4.1 `batched` flag removed (bit 1 reserved; payload bound corrected to `ipc.max_frame - 2`); lifecycle-state casing unified to uppercase across FSMs, tables, rows, event payloads, and diagnostics; Table 4.7 lane-0 overflow repaired (non-blocking posters, intent coalescing, reserved emergency slot, `overflow_collapsed` counter, `runtime.queue.overflow` diagnostic); event-sequence domain cross-reference corrected to [file 04]; concrete drain-cycle and per-lane batch caps added to §4.4.5; HELLO/WELCOME prose aligned with Table 4.3 (capabilities, view spec, theme digest); canonical `view.state.changed` event added and bound in AVUI-RUN-027; focus/scroll/selection/filter preservation bound as AVUI-RUN-043; legacy provenance aliases normalized to `DS:*`/`D01:*`; language-neutral exception classes in AVUI-RUN-004; no-dangling-focus reference routed to [file 04]. | AVUI-RUN-001…043, AVUI-BCK-001…003 | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (22 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-RUN-001, AVUI-RUN-003, AVUI-RUN-004, AVUI-RUN-006, AVUI-RUN-007, AVUI-RUN-008, AVUI-RUN-010, AVUI-RUN-011, AVUI-RUN-019, AVUI-RUN-022, AVUI-RUN-024, AVUI-BCK-002, AVUI-BCK-003, AVUI-RUN-027, AVUI-RUN-029, AVUI-RUN-030, AVUI-RUN-032, AVUI-RUN-038, AVUI-RUN-039, AVUI-RUN-040, AVUI-RUN-041, AVUI-RUN-042 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
| 1.0.0-draft.2 | 2026-12-13 | R1 wave-end ratification: ratified five DESIGN 17 rows — AVUI-RUN-048/049/050/053 (worker handles, lifecycle observation records, group exclusivity, public cancellation) into the new §4.6.1 and Table 4.11, and AVUI-RUN-055 (diagnostics worker census) into Table 4.10; "§4.6 Version History" renumbered to §4.7; provenance qualified "D-34; …; ratified from DESIGN 17 (2026-12-13)" per AVUI-DOC-005/011. | AVUI-RUN-048, AVUI-RUN-049, AVUI-RUN-050, AVUI-RUN-053, AVUI-RUN-055 | R1 wave-end batch / orchestrator |
| 1.0.0-draft.3 | 2026-12-14 | R4 wave-end ratification: ratified four DESIGN 15 rows — AVUI-RUN-047 (one-transaction view-mode activation: one deactivation/activation pair, focus scopes suspended and restored, damage coalesced to a single frame, zero-or-one active-View invariant) into Table 4.6, and AVUI-RUN-044 (public scheduling facade with idempotent-cancel `TimerHandle`s), AVUI-RUN-045 (scheduler-driven transition engine with the shared byte-stable easing corpus), AVUI-RUN-046 (NONE/BASIC/FULL motion degradation with level-independent terminal state and callbacks) into the new §4.7 and Table 4.12; "§4.7 Version History" renumbered to §4.8; provenance qualified "D-34; …; ratified from DESIGN 15 (2026-12-14)" per AVUI-DOC-005/011. | AVUI-RUN-044, AVUI-RUN-045, AVUI-RUN-046, AVUI-RUN-047 | R4 wave-end batch / orchestrator |
| 1.0.0-draft.4 | 2026-12-14 | R6 wave-end ratification: ratified six DESIGN 17 rows — AVUI-RUN-051 (worker scalar progress: latest-value coalescing on the provider lane, counted rejection, bounded labels, no UI polling) and AVUI-RUN-052 (per-call deadline_ms 0<x≤600,000, cooperative cancel, typed retry-safe deadline record, fake-clock replay) into Table 4.11 with the new §4.6.2, plus the four Phase-A formalizations AVUI-RUN-054/056/057/058 (writer-context guard, C++ three-facility surface + pool-default declared difference, adopt/decline register, foreign-loop decline); provenance qualified "D-34; …; ratified from DESIGN 17 (2026-12-14)" per AVUI-DOC-005/011. | AVUI-RUN-051, AVUI-RUN-052, AVUI-RUN-054, AVUI-RUN-056, AVUI-RUN-057, AVUI-RUN-058 | R6 wave-end batch / orchestrator |
