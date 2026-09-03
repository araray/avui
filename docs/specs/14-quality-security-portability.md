## 15. Quality Attributes, Security, Accessibility, and Portability

**Document control:** version `1.0.0-draft.0`; status: draft; master file `14-quality-security-portability.md` of the 17-file Markdown master set; depends on all of files 00–13 (this chapter is cross-cutting: it resolves the forward references they make to the error model, redaction policy, threat model, trust-profile permission matrix, resource limits, performance targets, portability matrix, and verification strategy); feeds file 15 (acceptance scenarios, release gates, traceability matrix, reference environments) and file 16 (checklists, error code catalog).

This chapter owns the quality-attribute contract of AVUI: the error model and terminal-restoration obligations, the security architecture (baseline rules, trust-profile permission matrix, capability policy engine, secret redaction policy, threat model), accessibility and internationalization requirements, performance targets and the portability support matrix, and the testing, verification, and governance strategy with the risk register. Ownership boundaries are explicit [RAT §4]. This chapter owns the *normative redaction policy*, the *threat model*, the *trust-profile permission matrix*, *resource limits*, and the *risk register*. Protocol operation semantics and audit event meanings remain owned by [file 10]; audit-log storage, retention, record/replay mechanics, and crash-report plumbing remain owned by [file 13]; the error *exception hierarchy* and its surface contract remain owned by [file 13, §14.3.6]; terminal-restoration runtime mechanics (acquisition ordering, signal scoping) remain owned by [file 03, §4.1.4], with this chapter owning the prioritization and completeness obligations across failure classes. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter allocates the `AVUI-SEC`, `AVUI-REL`, `AVUI-PERF`, `AVUI-A11Y`, `AVUI-I18N`, `AVUI-PORT` (continuing at `AVUI-PORT-003`), and `AVUI-TEST` areas.

### 15.1 Error Model

#### 15.1.1 Error classification by scope and error boundaries

AVUI fails explicitly, preserves terminal integrity, localizes recoverable faults, and provides enough context for diagnosis; silently swallowed exceptions are nonconforming framework behavior [SRC-A §27.1]. Every framework error is classified into exactly one scope, and the scope determines the default response and the set of error boundaries that may contain it (retained item 142). Table 15.1 is the normative taxonomy; the `category` field of the structured error context (Schema 15.1) takes its values from the Scope column, and the exception hierarchy of [file 13, §14.3.6] aligns its `category` with the same values so one classification serves APIs, diagnostics, and audit.

**Table 15.1 — Error taxonomy by scope**

| Scope | Definition and examples | Default response | Containment boundary |
|---|---|---|---|
| `property` | Invalid value rejected at a property, binding, or command-argument boundary: out-of-range progress value, malformed typed argument, failed validation constraint. | Reject the change; retain the last valid value; emit a typed validation diagnostic with the config or call-site location. | Property/binding setter; no boundary traversal. |
| `widget` | Paint, measure, event-handler, or lifecycle-hook failure inside one widget instance. | Contain at the nearest error boundary; render the widget's error presentation state ([file 05, §6.1.2]) or disable the widget per boundary policy. | Nearest ancestor boundary (container or view). |
| `provider` | Provider or binding failure: timeout, spawn failure, parse failure, unavailable metric, connection loss. | Transition the provider to `DEGRADED`/`FAILED` per its lifecycle FSM ([file 06, §7.1.2]); retain last-good value per freshness policy; apply declared retry/backoff. | Provider scope; binding error policy of [file 06, §7.6.4]. |
| `view` | Fatal construction, layout-invariant, or overlay-composition failure confined to one view. | Replace the view with an error surface or return to a declared safe view; other views continue. | View boundary; application boundary on escalation. |
| `backend` | Terminal output/input failure, capability-discovery failure, resize-channel failure, or loss of the terminal device. | Retry only errors classified recoverable by the backend; otherwise initiate controlled shutdown with restoration (§15.1.3). | Backend boundary owned by the runtime; never a widget boundary. |
| `application` | Corrupted root invariants, unhandled fatal task failure, watchdog trip, or policy-selected fatal escalation from any lower scope. | Controlled fatal shutdown: restore the terminal, then emit diagnostics and the crash report pointer ([file 09, §10.5.4] panic surface; [file 13, Table 14.20] crash reports). | Application boundary (last resort). |

Error *boundaries* are declared containment points: any container or view may declare one, and the application root always has one (retained item 143) [SRC-A §27.2]. A boundary receives the structured failure context of Schema 15.1 and selects exactly one policy:

- **retry** — re-invoke the failed operation under an explicit, bounded retry policy (maximum attempts, backoff, jitter, reset condition, and a retryability precondition: the error's `retry_safe` flag must be `true` per AVUI-PLG-025);
- **replace** — substitute the failed subtree with a declared fallback (an error surface widget or a static placeholder), keeping the rest of the tree mounted;
- **disable** — keep the subtree mounted but mark it disabled and unavailable, with the failure exposed through the presentation-state contract;
- **propagate** — re-raise to the next enclosing boundary with the context intact (plugin wrapping rules of AVUI-PLG-024 apply);
- **shutdown** — request controlled application shutdown, which enters the restoration path of §15.1.3.

Two invariants bound this mechanism. First, escalation is monotone: a failure that exhausts the policies of every enclosing boundary reaches the application boundary, so there is no path on which an error is silently dropped; a boundary that declines to decide is treated as `propagate`. Second, boundaries never intercept process-fatal conditions: fatal signals, and the exception classes each language realization reserves for immediate propagation (for example `KeyboardInterrupt` in AVUI/Python when no cancellation policy claims it, per [file 09, §10.4.1]), bypass boundary dispatch entirely and go straight to the restoration path. Widget error presentation follows the user-safety rules of §15.1.2: the placeholder shows the user-safe summary and error code, never a traceback.

**Table 15.2 — Normative requirements: error classification and boundaries**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-REL-001 | Every framework error MUST be classified into exactly one scope of Table 15.1, and the classification MUST be carried as the `category` of the structured error context and of the exception hierarchy of [file 13, §14.3.6]. | Unit or property test (error-fixture corpus); API surface inspection | core-1.0 | retained item 142; [SRC-A §27.1] |
| AVUI-REL-002 | The default responses of Table 15.1 MUST apply when no boundary overrides them; suppressing an error without a typed diagnostic MUST NOT occur on any framework path. | Unit or property test; Soak, fuzz, or failure-injection run (exception-injection corpus) | core-1.0 | retained item 142; [SRC-A §27.1] |
| AVUI-REL-003 | Containers and views MUST be able to declare error boundaries, the application root MUST always provide one, and a boundary MUST select exactly one policy from retry/replace/disable/propagate/shutdown per failure. | Unit or property test (boundary matrix); Headless golden display-list test (error-surface corpus) | core-1.0 | retained item 143; [SRC-A §27.2] |
| AVUI-REL-004 | A boundary-declared `retry` MUST be explicit and bounded — maximum attempts, backoff, jitter, reset condition — and MUST honor the `retry_safe` flag (AVUI-PLG-025); user-triggered retry commands MUST be available for recoverable provider failures. | Unit or property test (retry fixtures under fake clock); Acceptance scenario run (degraded-provider scenario) | core-1.0 | retained item 143; [SRC-A §27.4] |
| AVUI-REL-005 | Error escalation MUST be monotone to the application boundary; a boundary that declines to decide MUST behave as `propagate`, and no path MAY drop an error without a typed diagnostic. | Unit or property test (escalation liveness); Soak, fuzz, or failure-injection run | core-1.0 | retained item 143; [SRC-A §27.2] |
| AVUI-REL-006 | Boundaries MUST NOT intercept process-fatal signals or language-reserved immediately-propagating exception classes; such conditions MUST enter the §15.1.3 restoration path directly. | Pseudo-terminal test with a VT parser; Soak, fuzz, or failure-injection run (signal corpus) | core-1.0 | retained items 143, 145; [SRC-A §27.2] |

#### 15.1.2 Structured error context and user-safe summaries

Every framework error carries a structured context so that one failure object serves the widget error surface, the diagnostics sink, the audit trail, the crash report, and the control plane's structured protocol errors (retained item 144) [SRC-A §27.3]. Schema 15.1 is the normative skeleton; the language realizations map it onto the exception-hierarchy fields of [file 13, §14.3.6] and the protocol error objects of [file 10].

**Schema 15.1 — Structured error context (`avui.error/v1`)**

```json
{
  "schema": "avui.error/v1",
  "code": "AVP-PROVIDER-TIMEOUT",
  "category": "provider",
  "summary": "Data source 'metrics.cpu' did not respond within 5 s; showing last good values.",
  "detail": "get() exceeded timeout after 3 attempts with backoff (traceId trc_77aa01…)",
  "object": { "address": "avui://app/ops/provider/metrics.cpu", "stableId": "metrics.cpu",
              "configSource": { "file": "app.yaml", "line": 41, "column": 9 } },
  "lifecycleState": "READY→DEGRADED",
  "sequence": { "event": 10231, "command": null, "sample": 55201 },
  "traceId": "trc_77aa01…",
  "causeChain": [ { "type": "TimeoutError", "message": "deadline exceeded" } ],
  "retrySafe": true,
  "remediation": "Check that the metrics daemon is running; increase providers.metrics.cpu.timeout.",
  "sanitized": { "applied": true, "removed": ["control-characters"], "secretsRedacted": true }
}
```

Field contract: `code` is a stable machine-readable identifier from the error-code catalog (collected in [file 16]); `category` is one Table 15.1 scope; `summary` is the *user-safe* single-sentence form rendered on widget error surfaces and notifications; `detail` is the technical form routed to logs, the inspector, and crash reports; `object` carries the control address or stable ID of the failing object plus its configuration source location where one exists; `lifecycleState` records the lifecycle state of the failing scope at raise time; `sequence` correlates the error with event, command, and provider-sample sequence numbers; `traceId` is mandatory and joins the observability correlation chain (AVUI-OBS-003); `causeChain` preserves the original exception chain with plugin-origin wrapping per AVUI-PLG-024; `retrySafe` gates the boundary retry policy; `remediation` is an operator-facing hint where known; `sanitized` attests that sanitization ran.

Sanitization is normative, not cosmetic. Before any field of Schema 15.1 is displayed, logged, audited, or persisted: (1) secret values are redacted under the policy of §15.2.4 — a `summary` or `detail` never contains a resolved secret, and fields built from untrusted interpolation pass the same filters as persistence writes (AVUI-SER-004); (2) control characters in untrusted text (C0/C1 controls other than tab/newline in multi-line detail, and all OSC content) are removed, escaped, or visibly represented, so an error built from hostile provider output cannot inject terminal escapes ([file 04, §5.3.4] policy applies); (3) `summary` is bounded in length and single-line. User-facing surfaces show `summary` plus `code`; tracebacks and full context belong to logs, the inspector, and crash reports [SRC-A §27.7]. Attempted out-of-bounds writes are prevented by painter clipping ([file 04, §5.2.4]); in development mode an attempted out-of-bounds write emits a `widget`-scope diagnostic identifying the widget, local and absolute coordinates, and the clipping rectangle [SRC-A §27.6].

**Table 15.3 — Normative requirements: structured error context**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-REL-007 | Every framework error MUST carry a Schema 15.1 context with at least code, category, user-safe summary, detail, object identity, trace ID, retry-safety flag, and sanitization attestation. | Schema validation test (error corpus); Unit or property test | core-1.0 | retained item 144; [SRC-A §27.3] |
| AVUI-REL-008 | Before display, logging, audit, or persistence, error fields MUST be sanitized: secrets redacted per §15.2.4, untrusted control characters and OSC content removed or escaped, and summaries bounded to one line. | Soak, fuzz, or failure-injection run (hostile-text and secret-injection corpus); Pseudo-terminal test with a VT parser | core-1.0 | retained item 144; [SRC-A §27.7]; DS:SEC-011 |
| AVUI-REL-009 | User-facing error surfaces MUST present the user-safe summary and code only; tracebacks and full context MUST be confined to logs, the inspector, and crash reports. | Headless golden display-list test (error-surface corpus); Specification review | core-1.0 | retained item 144; [SRC-A §27.7] |
| AVUI-REL-010 | In development mode, an attempted out-of-bounds painter write MUST emit a diagnostic naming the widget, local and absolute coordinates, and clipping rectangle; in production the write MUST be clipped and counted, with the count surfaced through diagnostics per the painter policy of [file 04, §5.2.4]. | Unit or property test (clipping fixtures); Headless golden display-list test | core-1.0 | retained item 144; [SRC-A §27.6]; AVUI-REN-004 cross-reference |

#### 15.1.3 Terminal restoration as the highest-priority obligation

A framework that corrupts the user's terminal fails its primary duty of care, so terminal restoration outranks every other shutdown-time concern, including diagnostic completeness (retained item 145). The mechanics — acquisition as the first guarded startup operation, fixed-order restoration sequence with an escape-sequence fallback, hook scoping, and print-after-restore ordering — are owned by [file 03, §4.1.4] (AVUI-RUN-004, AVUI-BCK-001, AVUI-BCK-002). This section owns the *completeness* obligation: the set of exit paths on which restoration is attempted, and the priority rules among competing shutdown work [SRC-A §27.5].

Restoration is attempted after every path in this closed list: normal application exit; cancellation via the cancellation policy of [file 09, §10.4.1]; keyboard interrupt (`KeyboardInterrupt` and its C++ equivalent); any unhandled application exception reaching the application boundary; partial backend initialization failure (mode changes already applied when startup fails); a fatal policy decision from any error boundary (`shutdown`, §15.1.1); and process signals that can safely execute cleanup (`SIGTERM`, `SIGHUP`, `SIGINT`, and the Windows console control events), with signal handlers that perform only async-signal-safe work and defer the real cleanup to the runtime per [file 03]. Two priority rules resolve contention. First, restoration precedes diagnostics: tracebacks, crash-report pointers, and error summaries print only after the terminal is restored, so diagnostic output can never interleave with raw-mode bytes (AVUI-RUN-004). Second, restoration is best-effort-total: if the orderly sequence fails, the fallback escape-sequence reset runs; if even that fails, the failure is reported to stderr in canonical mode and the runner points the user at the explicit terminal-reset tool; a restoration failure never aborts remaining cleanup (aggregated cleanup errors per [file 03, §4.3.3]). Graceful shutdown — cancellation grace, scope teardown, backend restore — completes within the performance ceiling of Table 15.15 (§15.4.1).

**Table 15.4 — Normative requirements: terminal restoration**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-REL-011 | Terminal restoration MUST be attempted on every exit path of the §15.1.3 closed list — normal exit, cancellation, keyboard interrupt, unhandled exception, partial backend initialization failure, fatal boundary policy, and safely handleable signals. | Pseudo-terminal test with a VT parser (exit-path matrix); Acceptance scenario run (crash/restore scenario) | core-1.0 | retained item 145; [SRC-A §27.5]; DS:API-001, DS:API-002 |
| AVUI-REL-012 | Restoration MUST precede diagnostics: tracebacks, crash-report pointers, and error summaries MUST be emitted only after restoration completes, and a restoration failure MUST NOT abort remaining cleanup. | Pseudo-terminal test with a VT parser; Soak, fuzz, or failure-injection run | core-1.0 | retained item 145; AVUI-RUN-004 cross-reference |
| AVUI-REL-013 | Signal handlers installed by the runtime MUST perform only async-signal-safe work, deferring real cleanup to the runtime, and MUST be removed at shutdown; terminal `SIGINT` MUST never corrupt rendering. | Pseudo-terminal test with a VT parser (signal corpus); Specification review | core-1.0 | retained item 145; [RAT §6] |
| AVUI-REL-014 | A standalone runner MUST install an emergency restoration handler and MUST provide an explicit terminal-reset tool path for the case where in-process restoration fails. | Acceptance scenario run; Documented manual procedure | core-1.0 | retained item 145; [SRC-A §27.5]; [SRC-B §18 R12] |
| AVUI-REL-015 | Graceful shutdown — cancellation grace, scope teardown, and backend restoration — MUST complete within the ceiling of Table 15.15 after cancellation is requested. | Performance gate; Pseudo-terminal test with a VT parser | core-1.0 | retained items 145, 151; [RAT §10] |

### 15.2 Security Architecture

AVUI is a UI framework, not a sandbox [SRC-A §29.1]: application code and in-process plugins execute with the host user's full privileges and are trusted; declarative files, provider output, and external agents are the untrusted surfaces. The security architecture therefore concentrates on four boundaries — declarative documents, untrusted text, executed commands, and external agents — and on making every trust decision explicit, defaulted-deny, and auditable. Two explicit non-protections are inherited and documented as such, because an undocumented limitation is indistinguishable from a vulnerability [SRC-B §14.2]: the framework does not itself sandbox the commands it runs (sandbox hooks of §15.2.4 are an integration point, not a guarantee), and a `trusted` configuration is equivalent in power to a script, which is exactly why trust elevation is explicit (D-20).

#### 15.2.1 Baseline security rules

Eight baseline rules apply unconditionally, in every profile and trust stance (retained item 152). Each names its enforcement point and its owning mechanism; this chapter owns the rules, not every mechanism.

**Table 15.5 — Baseline security rule catalog**

| # | Rule | Enforcement point (owner) |
|---|---|---|
| B1 | **No arbitrary config code.** Declarative documents are data: no `eval`/`exec`, no serialized callables, no arbitrary module import from YAML names, safe-parsers only; transforms use registered names or the restricted predicate grammar (D-15). | Loader and transform engine ([file 07], [file 06, §7.6.3]); DS:SEC-002, DS:SEC-003 |
| B2 | **Shell off by default.** Command sources use argv form; string commands are tokenized without a shell; `shell: true` is an explicit escape hatch that marks the document an executable artifact and is rejected under restricted stance or `--no-shell` (AVUI-CFG-001, AVUI-CFG-002). | Command providers ([file 06, §7.3.1]); DS:SEC-004, DS:SEC-005 |
| B3 | **Sanitized text.** All provider, subprocess, file, and user text is data: ANSI stripped by default, OSC always stripped, terminal title never set from data, control characters handled per widget policy. | Text pipeline ([file 04, §5.3.4]); DS:SEC-007, DS:SEC-016 |
| B4 | **Bounded resources.** Every input-driven allocation and every retry/queue/buffer/grammar has a declared bound with visible drop accounting (per-mechanism defaults are recorded in [file 03, §4.4], [file 06, §7.5], and [file 08, §9.2.2]; performance-relevant ceilings in Table 15.15). Per-operation control-plane ceilings are declared with the operation: `config.reload` carries a per-operation envelope ceiling of 16 MiB (a declared override of the 256 KiB default, recorded in the operations catalog entry and the capability profile), a canonical `arguments.document` JSON depth bound of 64, at most 4,096 change entries and 256 diagnostics per result, `detail` strings of at most 256 single-line sanitized Unicode scalar values, and an operation timeout of 60 s with 5–300 s bounds (validation and classification run on a bounded worker inside the budget; they never block the UI writer). Oversized or over-deep reload requests are rejected atomically before any capability check result is acted on; nothing is partially parsed into effect. | Runtime, providers, parsers, selectors ([file 03, §4.4], [file 06, §7.5], [file 08, §9.2.2]); control plane ([file 10, §11.3.1], ADR-0002); DS:SEC-009 |
| B5 | **Path policy.** File APIs normalize and validate paths; includes are bounded with cycle detection and network disabled by default; exports and snapshots write atomically avoiding symlink/permission pitfalls; state files default mode 0600, directories 0700. | Config includes ([file 07, §8.3.1]), persistence ([file 13, §14.1.2]); DS:SEC-015; [SRC-A §29.7] |
| B6 | **Secret redaction.** Secrets exist only as redacted wrapper values or `${secret:…}` references and are redacted before logs, snapshots, errors, inspector views, audit records, and crash reports (§15.2.4 owns the policy). | Redaction filters at the write points of [file 13]; [SRC-A §29.8]; DS:SEC-014 |
| B7 | **Plugin allowlists.** Discovery is allowlisted; auto-discovery is disabled in hardened mode; `module:function` handler references resolve only within declared `--plugin-path` directories, never by arbitrary import-path search or from world-writable directories. | Plugin discovery ([file 13, §14.3.3]); DS:SEC-013 |
| B8 | **Unsafe serialization forbidden.** No pickle or native-object deserialization of untrusted data anywhere, including IPC envelopes, snapshots, and recordings; YAML safe-loading only; JSON is the snapshot serialization [RAT §8]. | Envelope and persistence layers ([file 03, §4.2.6], [file 13]); DS:SEC-006; [SRC-A §29.9] |

**Table 15.6 — Normative requirements: baseline security rules**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SEC-001 | Declarative documents MUST be data-only: no `eval`/`exec`, no serialized callables, no arbitrary module import from document names, safe YAML/JSON parsing only; violations MUST be validation errors. | Unit or property test (malicious-config corpus); Soak, fuzz, or failure-injection run (loader fuzz) | core-1.0 | retained item 152; DS:SEC-002, DS:SEC-003; D-15 |
| AVUI-SEC-002 | Shell execution MUST be off by default; `shell: true` MUST mark the containing document an executable artifact, warn at startup naming the provider and location, and be rejected under restricted stance or `--no-shell`. | Acceptance scenario run (shell-gating matrix); Unit or property test | core-1.0 | retained item 152; DS:SEC-004, DS:SEC-005; D-14; C-12 |
| AVUI-SEC-003 | Untrusted text MUST be sanitized per B3: ANSI stripped by default, OSC always stripped, and data-driven terminal-title changes MUST NOT be possible. | Pseudo-terminal test with a VT parser (escape-injection corpus); Unit or property test | core-1.0 | retained item 152; DS:SEC-007, DS:SEC-016 |
| AVUI-SEC-004 | Every input-driven allocation, queue, buffer, retry, and grammar MUST carry a declared bound with visible drop accounting; unbounded growth under hostile or flooded input MUST NOT occur. | Complexity or resource-bound analysis; Soak, fuzz, or failure-injection run (flood corpus) | core-1.0 | retained item 152; DS:SEC-009 |
| AVUI-SEC-005 | File-related APIs MUST normalize and validate paths; include expansion MUST be bounded with cycle detection and network disabled by default; snapshot/state files MUST default to mode 0600 and directories 0700 where the platform supports POSIX-style permissions. | Unit or property test (path-traversal corpus); CI matrix entry (permission check) | core-1.0 | retained item 152; [SRC-A §29.7]; DS:SEC-015; [RAT §8] |
| AVUI-SEC-006 | Secrets MUST exist only as redacted wrapper values or `${secret:…}` references and MUST be redacted before any log, snapshot, error, inspector, audit, or crash-report write. | Soak, fuzz, or failure-injection run (secret-injection sweep across all sinks); Schema validation test | core-1.0 | retained item 152; N-38; DS:SEC-014 |
| AVUI-SEC-007 | Plugin discovery MUST be allowlisted, auto-discovery MUST be disabled in hardened mode, and handler references MUST resolve only within declared plugin paths, never from world-writable directories. | Unit or property test (discovery corpus); Specification review | core-1.0 | retained item 152; DS:SEC-013; retained items 133–134 |
| AVUI-SEC-008 | Pickle and native-object deserialization of untrusted data MUST NOT be used in any framework path, including IPC envelopes, snapshots, and recordings. | Specification review (dependency and code scan); Soak, fuzz, or failure-injection run (envelope fuzz) | core-1.0 | retained item 152; DS:SEC-006; [SRC-A §29.9] |
| AVUI-SEC-009 | The non-protections of §15.2 — no built-in command sandboxing, trusted configs equivalent to scripts — MUST be documented in the security section of the user documentation. | Specification review | core-1.0 | retained item 152; [SRC-B §14.2] |

#### 15.2.2 Trust profile permission matrix

The trust stances are owned declaratively by [file 07, §8.4] — `inspect-only`, `restricted`, `trusted`, with unknown files defaulting to inspect-only for tooling and `restricted` for `run` (AVUI-CFG-025, AVUI-CFG-026; D-20) — and command-declaring documents are executable artifacts even in restricted mode (C-12). This chapter owns the *runtime permission matrix* the stances resolve to: for each capability in the unified vocabulary, what each stance permits. The unified vocabulary is normative here; [file 10, Table 11.11] grants are this vocabulary's control-plane spellings, with the fixed mapping `fs.read`/`fs.write` ↔ `filesystem.read`/`filesystem.write`, `net.access` ↔ `network.access`, `secret.reveal` ↔ `secrets.reveal`, and process-spawning authority ↔ `process.*` surfaced through `provider.exec`, so the two vocabularies cannot fork.

**Table 15.7 — Trust profile permission matrix (runtime resolution)**

| Capability (unified name) | inspect-only | restricted | trusted |
|---|---|---|---|
| `config.parse` — parse, validate, normalize, explain | granted | granted | granted |
| `process.execute` — run command providers/commands (argv) | denied | allowlisted providers only | granted per declared grant |
| `process.shell` — `shell: true` execution | denied | denied (rejected at validation) | granted only by explicit grant; still warns |
| `filesystem.read` — file providers, includes | document-adjacent includes only (bounded) | allowlisted roots | granted per declared roots |
| `filesystem.write` — exports, snapshots, file writes | denied | snapshots/state in the §15.2.1 state directory only | granted per declared roots |
| `network.access` — HTTP/socket providers, remote includes | denied | denied (validation error) | granted per declared origins |
| `secrets.read` — resolve `${secret:…}` at point of use | denied | granted for allowlisted providers | granted per declared reference |
| `secrets.reveal` — display a resolved secret to the operator | denied | denied | scoped reveal in trusted prompts only (§15.2.4) |
| `plugins.load` — load declared plugins | denied | denied (validation error) | granted for allowlisted entries |
| `clipboard.write`, `terminal.hyperlink` — terminal side-effect enhancements | denied | denied unless explicitly enabled | granted per declared grant |
| `controlplane.enable` — start MCP/AHP adapters | denied | denied (validation error) | granted only by explicit enable block ([file 07, §8.6.3]; N-46) |
| `config.reload` — apply a validated configuration delta to the running application (ADR-0002) | denied | denied (validation error) | granted per explicit `config.reload` control grant ([file 10, Table 11.11]; S3 consent routing applies to external sessions) |

Three matrix invariants are normative. First, unknown or undeclared capabilities resolve to *denied* in every stance — there is no ambient wildcard grant, mirroring the profile-matrix rule of [file 07, §8.4.1]. Second, the matrix is monotone in trust: nothing permitted under `inspect-only` is forbidden under `restricted`, and nothing permitted under `restricted` is forbidden under `trusted` for the same declared grant; elevation adds, never subtracts. Third, elevation is explicit and attributable: moving a document from its default posture to `trusted` requires a CLI grant flag or a recorded per-file trust decision, displayed together with the document's executable-artifact classification and the file-permission warning of AVUI-CFG-026 before any execution.

**Table 15.8 — Normative requirements: trust profile permission matrix**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SEC-010 | Runtime permission decisions MUST resolve per Table 15.7 against the document's trust stance, using the unified capability vocabulary with the fixed mapping to the [file 10, Table 11.11] grant IDs; undeclared capabilities MUST resolve to denied. | Profile conformance test (stance-by-capability corpus); Acceptance scenario run (stance matrix) | core-1.0 | retained item 152; C-12; D-20; [RAT §4] |
| AVUI-SEC-011 | The matrix MUST be monotone in trust and free of ambient wildcard grants; a document without an explicit, attributable trust grant MUST execute under the default posture of D-20. | Acceptance scenario run (unknown-file posture); Threat-model or risk analysis | core-1.0 | D-20; C-12 |
| AVUI-SEC-012 | A document declaring commands or command providers MUST be classified, reported, and displayed as an executable artifact before any execution, in every stance including restricted. | Acceptance scenario run; Schema validation test (classification corpus) | core-1.0 | C-12; D-20; DS:SEC-001 |
| AVUI-SEC-013 | `controlplane.enable` MUST be denied under inspect-only and restricted stances and MUST require an explicit enable block under trusted stance; enabling MCP/AHP MUST grant no ambient authority beyond the session's declared grants (D-32). | Profile conformance test; Protocol conformance test (MCP/AHP) | optional-capability | N-46; D-27; D-32; N-62 |

#### 15.2.3 Capability policy engine

The capability policy engine is the single decision point through which every capability check — declarative, interactive, or external-agent — passes (N-36). It consumes three inputs: the document's declared capability requests (the `capabilities:` blocks of the profile matrix, [file 07, §8.4.1]), the runtime context (trust stance, active profile, initiator identity — local operator, provider, plugin, or an MCP/AHP session), and the recorded policy decisions. It produces one of three verdicts: `granted`, `denied`, or `consent-required`. `consent-required` routes to a runtime prompt — the approval overlay of [file 09, §10.3.1] for interactive sessions, the consent routing of [file 10, §11.7.2] for external agents — presenting the capability, the requester, the arguments with sensitive values redacted, and the consequences. Prompt outcomes follow the allow/deny/remember policy model: **allow once**, **deny once**, **allow for session**, **remember** (persisted as a recorded policy decision), with policy ceilings that cap what `remember` may cover — remembered decisions never widen a trust stance, never apply to `secrets.reveal` beyond the session, and are revocable from the introspection surfaces. Every verdict — including auto-denials and prompt timeouts (default deny) — is an auditable event written through the audit pipeline of [file 10, Schema 11.2] with the storage of [file 13, §14.4.4]. The default for unknown files and unknown requesters is restrictive per §15.2.2; restricted and inspect-only stances auto-deny prompts for capabilities the stance forbids rather than presenting them, because presenting them would invite consent fatigue against a policy the operator already set (AVUI-CTL-022).

**Table 15.9 — Normative requirements: capability policy engine**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SEC-014 | All capability checks — declarative, interactive, and external-agent — MUST pass through one policy engine returning exactly granted/denied/consent-required, consuming declared requests, runtime context, and recorded decisions. | Unit or property test (verdict corpus); Acceptance scenario run | core-1.0 | N-36 |
| AVUI-SEC-015 | Runtime prompts MUST present capability, requester identity, redacted arguments, and consequences, and MUST support allow/deny with once/session/remember scopes under the §15.2.3 ceilings; prompt timeout MUST default to deny. | Acceptance scenario run (approval-flow scenario); Unit or property test | core-1.0 | N-36; N-57; D-33 |
| AVUI-SEC-016 | Every verdict, including auto-denials and timeouts, MUST produce an audit record per [file 10, Schema 11.2]; remembered decisions MUST be persisted, revocable, and MUST NOT widen a trust stance. | Acceptance scenario run (audit-correlation scenario); Soak, fuzz, or failure-injection run | core-1.0 | N-36; N-40; D-33 |

#### 15.2.4 Sandboxing hooks, secret handling, supply chain, and audit security

**Command sandbox hooks.** The hook mechanism — registered wrapper chains such as `bwrap`, `sandbox-exec`, Job Object limit sets, or container runtimes receiving resolved argv, environment, and working directory — is owned by [file 06, §7.3.6] (N-37). The security framing owned here is threefold: hooks are a *defined integration point, not a security guarantee* — the framework validates the hook declaration and records its use in diagnostics and the audit feed, but asserts nothing about confinement; hook configuration is itself capability-gated (`process.execute` plus, where the hook raises privileges, an explicit declared grant); and a hook spawn failure is classified as a `provider`-scope spawn failure under Table 15.1, never silently bypassed — a command that cannot start under its declared hook does not run unwrapped.

**Redacted secret handling.** Secrets are values of a dedicated redacted-string type, not ordinary strings (N-38): the type carries the secret's value with a display form that is always a fixed mask; its string conversion, serialization, logging, and snapshot paths yield the mask by construction. Configuration names secrets only through `${secret:…}` references resolved at the point of use through the injected secret provider ([file 07, §8.3.2]); a document spelling a credential inline receives the `AVL-SECRET-INLINE` lint warning. The normative redaction policy, applied at the write points enumerated by [file 13] (before snapshot, recording, audit, and crash-report writes) and by this chapter (before error display/logging per §15.1.2, before consent-prompt rendering, and before control-plane result serialization), is: `secret`-classified values never appear in any form; `sensitive`-classified values are excluded by configured pattern filters, never masked-with-recoverable-content (AVUI-SER-004). Reveal is exceptional: a resolved secret may be displayed to the operator only inside a trusted-stance prompt with scoped, single-purpose reveal (`secrets.reveal`), never persisted, and the reveal itself is audited.

**Supply-chain metadata and SBOM.** Released binaries, bindings, and plugin packages carry supply-chain metadata (N-39): distribution origin and version for every registry entry per [file 13, §14.3.1], optional content hashes and signature verification performed outside core per [file 13, §14.3.4], and a software bill of materials (SBOM) for released C++ binaries, bindings, and the Python distribution so downstream consumers can audit the dependency closure. Every framework dependency carries purpose/ownership rationale, a supported version range, license review, and a security-update policy [SRC-A §32.4].

**Audit log security requirements.** The operator audit log (N-40) records commands invoked, approvals, exports, process executions, file writes, and configuration reloads; record semantics are owned by [file 10, §11.7.3] and storage/retention/integrity mechanics by [file 13, §14.4.4]. The security requirements owned here: redaction runs before write and secrets never reach the log; the digest-chained append-only segments provide tamper evidence — deletion or reordering is detectable — and not tamper proofing, a scope this threat model states explicitly; retention bounds are mandatory with recorded eviction so gaps are never silent; and the audit surfaces (log, introspection UI) remain reachable in headless mode through the CLI, because an operator locked out of oversight by a rendering failure is a security defect.

**Table 15.10 — Normative requirements: sandboxing, secrets, supply chain, audit security**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SEC-017 | Sandbox hooks MUST be validated declared integration points whose use is recorded in diagnostics and audit; a command whose declared hook fails to start MUST NOT run unwrapped. | Unit or property test (hook failure corpus); Soak, fuzz, or failure-injection run | core-1.0 | N-37; [RAT §4] |
| AVUI-SEC-018 | Secrets MUST be values of a redacted-string type whose string conversion, serialization, logging, and snapshot paths yield a fixed mask by construction; `secret`-classified values MUST NOT appear in any output sink. | Soak, fuzz, or failure-injection run (secret-injection sweep); Unit or property test (type-behavior corpus) | core-1.0 | N-38 |
| AVUI-SEC-019 | Secret reveal MUST occur only in trusted-stance prompts as scoped, single-purpose, audited `secrets.reveal` operations; revealed values MUST NOT be persisted. | Acceptance scenario run (reveal-prompt scenario); Threat-model or risk analysis | core-1.0 | N-38 |
| AVUI-SEC-020 | Released binaries, bindings, and the Python distribution MUST ship an SBOM, and registry/plugin metadata MUST carry origin and version with optional hash/signature verification outside core. | Delivery-pipeline inspection (SBOM presence); Packaging/install test in CI | staged-1.0 | N-39; [SRC-A §32.4] |
| AVUI-SEC-021 | The audit log MUST provide tamper-evident (not tamper-proof) digest chaining, mandatory bounded retention with recorded eviction, pre-write redaction, and headless reachability of audit surfaces. | Soak, fuzz, or failure-injection run (tamper corpus); Acceptance scenario run (CLI inspect) | staged-1.0 | N-40; D-33; [RAT §4] |
| AVUI-SEC-022 | Every framework dependency MUST carry purpose/ownership rationale, supported version range, license review, and security-update policy in the dependency registry. | Specification review; Delivery-pipeline inspection | core-1.0 | [SRC-A §32.4]; retained item 152 |

#### 15.2.5 External-agent threat model (MCP/AHP)

The external-agent surface adds a remote, potentially adversarial initiator to the four boundaries of §15.2. This threat model scopes what the mitigations of [file 10] do and do not claim; mechanism semantics remain owned there [RAT §4]. Assets at risk: terminal integrity, operator data (files, secrets, model contents), operator authority (commands, approvals), and audit fidelity. Adversaries: a malicious or compromised MCP client or AHP peer; malicious tool *output* consumed by a well-behaved agent; and a network attacker where remote transports are enabled.

**Table 15.11 — Threat-to-mitigation mapping**

| Threat | Description | Mitigation (owner) | Residual scope |
|---|---|---|---|
| T1 Confused deputy | An agent with legitimate session grants induces the application to exercise authority the agent itself lacks — for example invoking a provider command whose side effects exceed the session's declared scope. | Per-envelope grant checks at dispatch against Table 15.7 and [file 10, Table 11.11]; deny-by-default with inspect-only baseline (D-32); consent for S3 side-effect operations ([file 10, §11.7.2]); no ambient authority (N-62, AVUI-SEC-013). | Operator-approved actions remain possible; approval content must be truthful (T2). |
| T2 Prompt injection via tool output | Untrusted provider/tool text contains instructions or escapes aimed at the agent or the terminal. | Text is data (B3, AVUI-SEC-003); tool results use structured content with output schemas and human-readable fallback ([file 10, §11.4.1]); agent-supplied metadata never lowers policy (AVUI-MCP-008); annotations are hints, never authorization (D-33). | The *agent's model* may still act on injected instructions; AVUI bounds what acting can reach (grants), it cannot sanitize model reasoning. |
| T3 Consent fatigue | A flood of approval prompts trains the operator to allow reflexively. | Auto-deny (never prompt) for stance-forbidden requests (AVUI-CTL-022); consent scopes once/session/scoped/remembered with §15.2.3 ceilings; request-rate visibility and quarantine in the introspection UI ([file 10, §11.8.1]). | Session-scoped allows still concentrate risk in one session; `remember` is ceiling-capped and revocable. |
| T4 Transport attacks | Credential theft, session hijack, tampering, or origin spoofing on remote MCP (Streamable HTTP) or AHP (WebSocket) transports. | Remote transports require authentication, authorization, TLS where applicable, origin display, and disconnect cleanup ([file 10, §11.6]); local stdio/IPC inherits same-user OS protections; MCP session-handshake behavior of removed revisions is not resurrected (AVUI-MCP baseline, [RAT §3]). | TLS endpoints and credential custody are host responsibilities; the audit chain detects, not prevents, record tampering (AVUI-SEC-021). |
| T5 Replay/audit evasion | An agent attempts to hide actions by flooding or evicting audit records, or replays stale actions after reconnect. | Bounded audit with recorded eviction (no silent gaps); digest-chained records; AHP stale-action rejection against authoritative sequence numbers ([file 10, §11.5.3]). | Evicted history is gone; export-before-evict is an operator policy outside core. |

**Table 15.12 — Normative requirements: external-agent threat model**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SEC-023 | The mitigations of Table 15.11 MUST be implemented as cited from [file 10]; this threat model MUST be reviewed at each release and updated when protocol baselines change. | Threat-model or risk analysis; Protocol conformance test (MCP/AHP) | optional-capability | D-32; D-33; N-62; [RAT §4] |
| AVUI-SEC-024 | No agent-supplied metadata — MCP annotations, tool descriptions, AHP action metadata — MUST ever lower policy, widen a grant, or suppress a consent prompt. | Protocol conformance test (annotation-manipulation corpus); Threat-model or risk analysis | optional-capability | D-33; AVUI-MCP-008 cross-reference |
| AVUI-SEC-025 | Approval prompts MUST present truthful, injection-resistant content: redacted arguments, exact argv for executions, diff/preview for mutations, and a data-leaving indicator for egress, so T1/T2 cannot launder intent through the prompt itself. | Acceptance scenario run (approval-flow scenario); Soak, fuzz, or failure-injection run (hostile-prompt corpus) | optional-capability | D-33; N-57 |

### 15.3 Accessibility and Internationalization

#### 15.3.1 Accessibility

Terminal accessibility differs from graphical accessibility — there is no platform accessibility tree with the ubiquity of GUI toolkits — but AVUI still provides semantic structure, predictable keyboard behavior, non-color state signaling, and reduced-motion control, and it exposes that structure so tests and potential assistive adapters can consume it (retained item 147) [SRC-A §30.1]. Six obligations are normative.

1. **Complete keyboard operability.** Every core interactive feature is operable without a mouse; pointer-only activation is nonconforming. Keyboard and pointer activation converge on the same semantic command ([file 04, §5.6.3]), focus order is documented and traversable per [file 04, §5.6.2], and global emergency bindings are always available ([file 04, §5.6.6]).
2. **Visible, non-color-only focus.** The focused widget has a visible indicator in every bundled theme, including monochrome and high-contrast fallbacks; color alone never carries focus, error, selection, or presentation-state information (AVUI-WID-008). Indicators survive the `mono` capability profile of Table 15.17.
3. **Semantic tree exposure.** Widgets expose a semantic tree of nodes carrying role, accessible name, optional description, value and value range, states (enabled, focused, selected, checked, expanded, invalid, busy, modal), relationships (`labelled-by`, `described-by`), and logical row/column coordinates for tables [SRC-A §30.2]. Semantic data never depends on currently painted glyphs alone: the tree is derived from widget state, is serializable beside the display list ([file 04, §5.2.3]), is exposed through the control plane under the `tree.read` grant ([file 10, Table 11.11]), and serves headless tests, the inspector, recording/replay, and future assistive adapters identically.
4. **Modal semantics.** Modal overlays declare their modality: focus trapping and restoration follow the focus-scope state machine of [file 04, §5.6.2], the modal state is exposed on the semantic tree, and Escape/default/cancel key behavior follows the dialog contract of [file 05, §6.3.2]. A screen reader or test can always answer "what is modal right now."
5. **Reduced motion.** The runtime exposes a reduced-motion preference (operator-set, with environment detection where the platform supports it); when enabled, marquee, blinking, indeterminate progress, and animated transitions stop or use a static/less-disruptive representation per the rendering rules of [file 04, §5.3.5].
6. **Distinguishable states.** Every presentation state ([file 05, §6.1.2]) and every focus/selection/enablement state is visually and semantically distinct without relying on color alone, per AVUI-WID-008; this is verified under monochrome and degraded profiles, not asserted from theme inspection.

**Table 15.13 — Normative requirements: accessibility**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-A11Y-001 | Every core interactive feature MUST be operable without a mouse, with keyboard and pointer activation converging on the same semantic command; pointer-only activation MUST NOT occur in the shipped catalog. | Acceptance scenario run (keyboard-only navigation corpus); Headless golden display-list test | core-1.0 | retained item 147; [SRC-A §30.3] |
| AVUI-A11Y-002 | The focused widget MUST have a visible indicator in every bundled theme including monochrome and high-contrast fallbacks; focus, error, selection, and presentation states MUST NOT be conveyed by color alone. | Headless golden display-list test (under `mono` capability profile); Documented manual procedure | core-1.0 | retained item 147; [SRC-A §30.4]; AVUI-WID-008 cross-reference |
| AVUI-A11Y-003 | Widgets MUST expose a semantic tree carrying role, name, description, value/range, states, relationships, and table coordinates, derived from widget state rather than painted glyphs and serializable beside the display list. | Headless golden display-list test (semantic-tree corpus); Conformance parity suite | core-1.0 | retained item 147; [SRC-A §30.2]; N-34 |
| AVUI-A11Y-004 | The semantic tree MUST be exposed through the control plane under the `tree.read` grant and MUST serve headless tests, the inspector, and recording/replay identically. | Protocol conformance test (tree.read corpus); Acceptance scenario run | staged-1.0 | retained item 147; N-47; [SRC-A §30.10] |
| AVUI-A11Y-005 | Modal overlays MUST declare modality, trap and restore focus per the focus-scope machine, and expose the modal state on the semantic tree. | Headless golden display-list test (modal corpus); Acceptance scenario run | staged-1.0 | retained item 147; retained item 88 |
| AVUI-A11Y-006 | The runtime MUST expose a reduced-motion preference; when enabled, marquee, blink, indeterminate progress, and animated transitions MUST stop or use a less disruptive representation. | Headless golden display-list test (reduced-motion corpus); Unit or property test | core-1.0 | retained item 147; retained item 56; [SRC-A §30.5] |
| AVUI-A11Y-007 | Every presentation and interaction state MUST be visually and semantically distinguishable under monochrome and degraded capability profiles. | Headless golden display-list test (under Table 15.17 profiles); CI matrix entry | core-1.0 | retained item 147; retained item 80 |

#### 15.3.2 Internationalization

Framework-visible strings — validation messages, error summaries, keymap help, command-palette entries, dialog button labels, presentation-state announcements — are localizable (retained item 148) [SRC-A §30.6]. The framework ships one message catalog per locale with message IDs keyed to the error-code and string registries, English as the built-in fallback, and ICU-free baseline formatting so the core stays dependency-lean (D-22): pluralization and locale-aware number/date formatting integrate through an *optional* localization service (a dependency-injected service of [file 13, §14.3.5]), and applications select locales explicitly. The construction rule is strict: messages are never assembled by word-order-dependent concatenation of sentence fragments — a localizable string is one catalog entry with typed placeholders (`{count}`, `{provider}`), so translators control word order and plural forms. Locale and encoding remain capability inputs: under `LC_ALL=C` the framework runs correctly with ASCII-degraded glyphs and English messages, which the CI matrix of §15.5.2 exercises. Bidirectional text remains unsupported in the first release (D-23); the limitation is stated in the portability matrix of §15.4.2 rather than discovered by users.

**Table 15.14 — Normative requirements: internationalization**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-I18N-001 | All framework-visible strings MUST be localizable through a message catalog keyed by stable message IDs, with English as the built-in fallback. | Unit or property test (catalog completeness sweep); API surface inspection | core-1.0 | retained item 148; [SRC-A §30.6] |
| AVUI-I18N-002 | Messages MUST NOT be assembled by word-order-dependent concatenation; every localizable string MUST be one catalog entry with typed placeholders. | Specification review (string lint); Unit or property test | core-1.0 | retained item 148; [SRC-A §30.6] |
| AVUI-I18N-003 | Pluralization and locale-aware number/date formatting MUST integrate through an optional injected localization service; the core MUST NOT require a locale library. | API surface inspection; Unit or property test (fallback corpus) | optional-capability | retained item 148; D-22 |
| AVUI-I18N-004 | Under `LC_ALL=C` and non-UTF-8 locales the framework MUST run correctly with ASCII-degraded glyphs and fallback messages. | CI matrix entry (`LC_ALL=C`); Acceptance scenario run | core-1.0 | retained item 148; retained item 149; DS:THEME-020 |

### 15.4 Performance and Portability

#### 15.4.1 Performance model and the unified target table

AVUI's performance contract protects responsiveness without forcing constant redraw (retained item 151) [SRC-A §31.1]. Six model invariants precede any number. **Invalidation-driven idle**: with no pending input, timer, provider delta, or invalidation, the runtime performs no repaint work — there is no fixed high-frequency repaint loop; wakeups occur only for frame inputs. **Bounded queues**: every queue, buffer, and coalescing window is bounded per AVUI-SEC-004, so load degrades to visible drops, never to unbounded latency or memory. **O(visible) virtualization**: list/table/tree rendering cost is proportional to visible rows, never total rows, with sorting/filtering maintaining an index vector recomputed on change ([file 05, §6.4]; DS:PERF-002). **O(1) identity**: widget lookup by ID is expected O(1) ([file 08, §9.3.1], AVUI-TAG-014). **O(depth) routing**: targeted event dispatch costs O(tree depth) ([file 04, §5.6.6]). **Measured stages**: the frame pipeline emits per-stage durations (invalidation, style, measure, arrange, paint, compose, diff, commit) per AVUI-OBS-008, so regressions attribute to a stage. Operations exceeding 50 ms run off the UI path on bounded executors or managed workers and show progress in the owning widget (DS:PERF-001; AVUI-RUN-010); development mode detects and reports handlers exceeding configurable thresholds [SRC-A §31.6].

Table 15.15 is the single unified target table required by [RAT §10]: one workload-scaled ceiling set with separate AVUI/C++ and AVUI/Python measurement columns and an explicit reference-environment field. Numbers become release gates only after the reference environments and terminal profiles are recorded in [file 15, §16.2.3]; until then every value is a *provisional normative ceiling* [RAT §10]. Source-draft microbenchmarks — for example a <2 ms five-widget 80×24 Python frame, <150 ms worker spawn, <250 ms startup-to-first-frame [SRC-B §4.6] — are retained as provisional reference baselines for engineering orientation, not universal guarantees, and are explicitly marked provisional.

**Table 15.15 — Unified performance target table (provisional normative ceilings; reference environments recorded in [file 15, §16.2.3])**

| Metric and workload | AVUI/C++ measurement | AVUI/Python measurement | Reference environment | Status |
|---|---|---|---|---|
| Idle CPU after startup (no providers/animations) | ≤1% of one core | ≤1% of one core | Headless + local terminal profiles; 500-widget dashboard | Ceiling (RAT §10) |
| Key-to-visible-update p95, no expensive handler | ≤50 ms | ≤50 ms | Local terminal, interactive profile | Ceiling (RAT §10); median ≤16 ms target [SRC-A §31.2] |
| Incremental frame p95, ≤10% changed cells, 120×40 | ≤16 ms | ≤16 ms | Headless deterministic profile | Ceiling (RAT §10) |
| Full frame p95, 200×60, ordinary text widgets | ≤50 ms | ≤50 ms | Headless + local terminal profiles | Ceiling (RAT §10) |
| Virtualized table paint | O(visible rows) | O(visible rows) | 100,000-row model, viewport 40 | Complexity ceiling (RAT §10) |
| 100,000-row table memory | Bounded and measured | Bounded and measured | 100,000 × 8-column table | Ceiling (RAT §10); legacy baseline <120 MB RSS provisional [SRC-B §4.6] |
| Graceful shutdown after cancellation grace | ≤2 s | ≤2 s | Framework-owned tasks, normal conditions | Ceiling (RAT §10); AVUI-REL-015 |
| Resize stabilization after final resize event | ≤100 ms | ≤100 ms | Local terminal, normal load | Provisional [SRC-A §31.2] |
| Startup to first frame | Measured, gated after baseline | Measured, gated after baseline | Reference runner, dashboard config | Provisional baseline <250 ms [SRC-B §4.6] |
| Worker spawn (isolation enabled) | Measured, gated after baseline | Measured, gated after baseline | Reference host | Provisional baseline <150 ms [SRC-B §4.6] |

**Table 15.16 — Normative requirements: performance**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PERF-001 | The runtime MUST be invalidation-driven: with no pending frame input it MUST perform no repaint work, and idle CPU MUST NOT exceed the Table 15.15 ceiling. | Performance gate (idle probe); Unit or property test (no-op tick) | core-1.0 | retained item 151; [SRC-A §31.2]; [RAT §10] |
| AVUI-PERF-002 | Virtualized list/table/tree paint MUST cost O(visible rows), and large models MUST NOT allocate one widget per row. | Complexity or resource-bound analysis; Performance gate (100,000-row corpus) | core-1.0 | retained item 151; retained item 81; DS:PERF-002 |
| AVUI-PERF-003 | Widget lookup by ID MUST be O(1) average, and targeted event routing MUST be O(tree depth). | Complexity or resource-bound analysis; Unit or property test | core-1.0 | retained item 151; [SRC-A §31.3] |
| AVUI-PERF-004 | Operations exceeding 50 ms MUST run off the UI path on bounded executors or managed workers and MUST surface progress in the owning widget; development mode MUST report handlers exceeding configurable thresholds. | Performance gate; Acceptance scenario run (slow-handler scenario) | core-1.0 | retained item 151; DS:PERF-001; [SRC-A §31.6] |
| AVUI-PERF-005 | The frame pipeline MUST emit per-stage durations over a bounded sliding window (AVUI-OBS-008), and CI MUST flag or fail regressions beyond configured thresholds. | Performance gate; Delivery-pipeline inspection | core-1.0 | retained item 151; [SRC-A §31.5] |
| AVUI-PERF-006 | The ceilings of Table 15.15 MUST be measured in the reference environments and terminal profiles recorded in [file 15, §16.2.3] before becoming release gates; source-draft microbenchmarks MUST be labeled provisional until so measured. | Performance gate; Traceability-matrix audit | core-1.0 | [RAT §10]; retained item 151 |
| AVUI-PERF-007 | Every queue, buffer, and coalescing window on the frame path MUST be bounded per AVUI-SEC-004, with overload degrading to visible drops rather than unbounded latency or memory. | Soak, fuzz, or failure-injection run (flood corpus); Complexity or resource-bound analysis | core-1.0 | retained items 151, 13; [file 01, §2.1.2, Table 2.1 P-7] |
| AVUI-PERF-008 | Graceful shutdown MUST complete within the Table 15.15 ceiling after cancellation grace (AVUI-REL-015). | Performance gate; Pseudo-terminal test with a VT parser | core-1.0 | retained items 145, 151; [RAT §10] |

#### 15.4.2 Portability degradation and support matrix

Portability is a designed posture, not an accident: every terminal and platform capability varies, and applications remain usable across the variance (retained item 149) [SRC-A §32.2]. Platform tiers are fixed: Linux, macOS, and Windows are first-class (AVUI-PORT-001, D-11) with the Windows tiering of [file 04, §5.1.5] (VT preferred, ConPTY for hosted sessions, legacy console API fallback, no fake SIGWINCH assumptions); degraded environments obey the contract of AVUI-PORT-002 (`TERM=dumb` refuses interactive mode or offers render-once; SSH/tmux/screen degrade under bounded probe timeouts). Table 15.17 is the normative degradation/support matrix: for each capability axis it fixes the preferred behavior, the mandated fallback, and the support tier. The rule across every row is "degrade, never hang, never crash"; each enhancement is capability-gated against the immutable per-frame capability profile of [file 04, §5.1.2] with a functional fallback, and unsupported or OS-specific providers and values are capability-gated with clear diagnostics on unsupported platforms [SRC-A §32.7].

**Table 15.17 — Portability degradation and support matrix**

| Capability axis | Preferred behavior | Mandated fallback | Support tiers and gating |
|---|---|---|---|
| Color | Direct SGR truecolor | 256-color → 16-color → monochrome with deterministic pair-exhaustion fallback and non-color state indicators (AVUI-A11Y-002); `NO_COLOR` respected | Tier 1: truecolor/256 terminals; tier 2: 16-color; degraded: `mono` profile; gated on capability profile color level ([file 04, §5.1.8]) |
| Mouse | Full reporting with capture | Pointer features inert; complete keyboard operability (AVUI-A11Y-001) is the fallback, not an alternative | Tier 1: xterm mouse modes; degraded: no-mouse; gated on capability profile |
| Focus events | Terminal focus in/out drives availability presentation | Polling/stateless operation; no behavior depends on focus events | Gated on capability profile; absence never corrupts state |
| Bracketed paste | Delimited multi-line paste with size limits | Plain input stream with paste sanitization; paste limits enforced either way ([file 04, §5.6.5]) | Gated on capability profile |
| Unicode | UTF-8 with UAX #29 graphemes and UAX #11 widths; emoji and combining sequences intact | ASCII glyph-set degradation under `LC_ALL=C`/non-UTF-8 (AVUI-I18N-004); ambiguous-width policy per profile; bidi unsupported this release (D-23) | Tier 1: UTF-8 locales; degraded: ASCII; gated on locale and Unicode profile |
| Terminal size | Full layout at declared geometry | Below minimum viable size (20×5 degraded floor), the too-small-terminal fallback renders a minimal surface and recovers on resize ([file 04, §5.4.4]) | Degraded below 20×5; resize settles to a correct frame per Table 15.15 |
| Terminal identity | Full capability discovery with profile database ([file 04, §5.1.3]) | `TERM=dumb` → render-once/plain-text mode (AVUI-PORT-002); SSH/tmux/screen → bounded probe timeouts with multiplexer profile entries | `TERM=dumb` is a valid CI target, never a crash |
| OS integration | POSIX signals/self-pipe; Windows console events/ConPTY | Windows legacy console API fallback with polling where signals are absent | Tier 1: Linux/macOS/Windows (AVUI-PORT-001); documented per-backend deltas in [file 04, §5.1.4] |

**Table 15.18 — Normative requirements: portability**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PORT-003 | Every enhanced behavior MUST be capability-gated against the per-frame capability profile with a functional fallback per Table 15.17; degradation MUST never hang or crash. | Backend conformance suite; CI matrix entry (profile sweep) | core-1.0 | retained item 149; [SRC-A §32.2] |
| AVUI-PORT-004 | The application MUST remain usable under monochrome, no-mouse, no-focus-events, no-bracketed-paste, ASCII-only, and minimum-size conditions, per the fallback column of Table 15.17. | Headless golden display-list test (under degraded profiles); Acceptance scenario run | core-1.0 | retained item 149; [SRC-A §32.2] |
| AVUI-PORT-005 | Under `TERM=dumb` the runtime MUST refuse interactive mode or offer render-once/plain-text mode, and this path MUST be exercised in CI. | CI matrix entry (`TERM=dumb`); Acceptance scenario run (CLI acceptance scenarios) | core-1.0 | retained items 30, 149; AVUI-PORT-002 cross-reference |
| AVUI-PORT-006 | Under non-UTF-8 locales the framework MUST degrade glyph sets to ASCII and MUST keep width calculations consistent between measure and paint. | CI matrix entry (`LC_ALL=C`); Unit or property test (width-invariant corpus) | core-1.0 | retained item 149; DS:THEME-020 |
| AVUI-PORT-007 | Bidirectional text MUST be documented as unsupported in this release in the portability matrix and user documentation; cursor/selection APIs MUST keep the grapheme-domain positions that do not foreclose future support. | Specification review; API surface inspection | core-1.0 | D-23; [file 04, §5.3.2] cross-reference |
| AVUI-PORT-008 | OS-specific providers, values, and behaviors MUST be capability-gated and MUST produce clear diagnostics on unsupported platforms; declarative manifests MUST use UTF-8 and platform-neutral paths where possible. | Backend conformance suite; Build-matrix verification | core-1.0 | retained item 149; [SRC-A §32.7] |
| AVUI-PORT-009 | Windows MUST behave per the documented tiering of [file 04, §5.1.5] — VT preferred, ConPTY for hosted sessions, legacy console fallback, console-event or polled resize — with no fake `SIGWINCH` assumptions. | Backend conformance suite (Windows); CI matrix entry | core-1.0 | D-11; N-32; AVUI-PORT-001 cross-reference |

### 15.5 Testing, Verification, and Governance

#### 15.5.1 Verification strategy

The central testability claim is inherited and binding: the display list is a pure function of (view model, geometry, resolved style, capabilities) for a fixed frame input (AVUI-RUN-002, C-11), which makes headless deterministic testing, golden display lists, and record/replay meaningful (retained item 150) [SRC-B §13]. Verification is layered so that each layer catches the defect class the layer below cannot; the verification-method registry of [file 00, §1.3.1] names the phrases requirement rows use, and Table 15.19 maps the layers to the base methods.

**Table 15.19 — Verification layer matrix**

| Layer | Technique (registry phrase) | Base method | Key assertions |
|---|---|---|---|
| Unit and property | Unit or property test | Test | Text-layout width invariants (truncation never exceeds width, graphemes never split); layout determinism and remainder rules; damage soundness; buffer capacity and drop accounting; parser totality; retry-safety truthfulness |
| Headless golden | Headless golden display-list test | Test | Display lists diff structurally against golden files (stable across terminfo/width-table updates); cell-matrix "screenshots" as secondary artifacts; damage sets minimal; goldens regenerate only by explicit commit |
| Backend conformance | Backend conformance suite | Test | All backends — headless, curses, direct ANSI/VT, Windows Console/ConPTY — satisfy the same normalized behavior contract of [file 04, §5.1.1]; exceptions documented as capability differences |
| Terminal fidelity | Pseudo-terminal test with a VT parser | Test | Real backend output against a PTY, parsed by a VT parser, reproduces the expected cell matrix — catches cursor desync, wide-character advance errors, pair exhaustion, missing flush that headless tests cannot [SRC-B §13.2] |
| Protocol conformance | Protocol conformance test (MCP/AHP); Conformance parity suite | Test | Envelope, capability, consent, audit, and session-FSM behavior per [file 10]; identical outcomes in C++ and Python (D-34) |
| Robustness | Soak, fuzz, or failure-injection run | Test | Fuzz: config loader, parsers, envelope decoders, Unicode stress corpus never crash and stay bounded; failure injection: worker crash/hang, provider faults, signal storms, backend loss; soak: sustained multi-provider load asserting RSS ceiling, file-descriptor stability, no zombie processes [SRC-B §13.4] |
| Performance | Performance gate | Test | Table 15.15 ceilings measured in reference environments; regressions fail or flag CI (AVUI-PERF-005) |
| Analysis | Threat-model or risk analysis; Complexity or resource-bound analysis | Analysis | Threat model of §15.2.5 reviewed per release; algorithmic ceilings of AVUI-PERF-002/003 argued and empirically spot-checked |
| Static gates | Delivery-pipeline inspection; CI matrix entry | Inspection | Typing gates (strict type-checking profile for AVUI/Python, warnings-as-errors and static analysis for AVUI/C++), lint gates, architecture gates (dependency-layering and import/include rules between modules), coverage gates with declared thresholds, and schema gates (JSON Schema validation of every shipped schema, golden, and corpus artifact) run in CI for both implementations and fail the pipeline on violation |
| Manual residual | Documented manual procedure | Demonstration | Real-terminal smoke passes, theme review, accessibility walkthroughs — the small set automation cannot cover, enumerated in the release checklist |
| Release qualification | Acceptance scenario run; CI matrix entry | Test | The scenario catalog and gates of [file 15]; checklist below |

Static gates run before and alongside the dynamic layers: typing, lint, architecture, coverage, and schema gates execute in CI on every change for both implementations, and a gate failure blocks the pipeline before dynamic suites spend resources on a build that is already known-bad. Determinism infrastructure is a precondition for the dynamic layers: tests inject clock, randomness, and ID providers ([file 03, §4.4.4] virtual time), and golden files are regenerated only through an explicit update flow whose diff is reviewed — a CI job asserts no golden changed unintentionally [SRC-B §13.3]. The **release qualification checklist** below is the skeleton; [file 16, §17.5.2] expands it with per-item requirement-ID references, and [file 15] owns the gates and acceptance scenario catalog it invokes.

**Release qualification checklist (skeleton).** A release candidate is qualified when, in both implementations: (1) every `core-1.0` and `staged-1.0` requirement row traces to at least one passing verification artifact in the traceability matrix; (2) the headless golden corpus, backend conformance suite, and pseudo-terminal fidelity suite pass on every CI matrix entry of Table 15.21; (3) the shared parity corpus passes with only machine-readably declared differences (D-34); (4) the soak run completes clean — RSS ceiling held, file descriptors stable, no zombie processes, restoration verified across the full §15.1.3 exit-path list; (5) fuzz and failure-injection corpora show no new crash, leak, or redaction failure; (6) performance gates of Table 15.15 pass in the recorded reference environments; (7) security checks pass — redaction sweeps, malicious-config corpus, permission-matrix corpus, threat-model review current; (8) the accessibility checklist (keyboard-only completion, mono-profile state distinctness, reduced motion) passes; (9) documentation, examples, and migration notes are current; (10) the risk register of §15.5.4 is reviewed and each residual risk dispositioned.

**Table 15.20 — Normative requirements: verification strategy**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-001 | A headless backend MUST drive real Applications deterministically (fake clock, scripted input, failure injection), and tests MUST assert on display lists against golden files as the primary assertion, with cell-matrix screenshots secondary. | Headless golden display-list test; Specification review | core-1.0 | retained items 4, 27, 150; DS:TEST-001 |
| AVUI-TEST-002 | Golden files MUST regenerate only through an explicit update flow with reviewed diffs; CI MUST fail on unintentional golden changes. | Delivery-pipeline inspection; CI matrix entry | core-1.0 | retained item 150; DS:TEST-011 |
| AVUI-TEST-003 | Property tests MUST cover text layout, layout solving, damage coalescing, buffers, and parsers with the invariants of Table 15.19. | Unit or property test | core-1.0 | retained item 150; [SRC-B §13.2] |
| AVUI-TEST-004 | All shipped backends MUST pass one backend conformance suite against the normalized behavior contract, with deviations declared as capability differences. | Backend conformance suite; Traceability-matrix audit | core-1.0 | retained item 150; [SRC-A §32.5] |
| AVUI-TEST-005 | Pseudo-terminal tests with a VT parser MUST cover cursor/wide-character/color/flush fidelity and the §15.1.3 restoration exit paths. | Pseudo-terminal test with a VT parser | core-1.0 | retained items 145, 150; DS:TEST-002 |
| AVUI-TEST-006 | Fuzz corpora MUST cover the config loader (never executes, raises only typed config errors), parsers (totality, bounded memory), envelope decoders, and Unicode stress text. | Soak, fuzz, or failure-injection run | core-1.0 | retained item 150; [SRC-B §13.4] |
| AVUI-TEST-007 | Soak runs MUST assert RSS ceiling, file-descriptor stability, absence of zombie processes, and input responsiveness under sustained multi-provider load. | Soak, fuzz, or failure-injection run | core-1.0 | retained item 150; DS:TEST-020 |
| AVUI-TEST-008 | Failure injection MUST cover worker crash and hang, provider faults, signal storms, and backend loss, asserting containment per Table 15.1 and restoration per §15.1.3. | Soak, fuzz, or failure-injection run | core-1.0 | retained items 143, 145, 150 |
| AVUI-TEST-009 | The release qualification checklist MUST be executed for every release candidate in both implementations, with results recorded against requirement IDs. | Delivery-pipeline inspection; Traceability-matrix audit | core-1.0 | retained items 150, 153 |
| AVUI-TEST-019 | CI MUST run static gates for both implementations on every change — typing, lint, architecture (dependency-layering and import/include rules), coverage against declared thresholds, and schema validation of shipped schemas, goldens, and corpus artifacts — and a gate failure MUST fail the pipeline. | Delivery-pipeline inspection; CI matrix entry | core-1.0 | retained item 150; [SRC-A §33]; [SRC-B §13] |

#### 15.5.2 CI matrix and shared corpus obligations

The CI matrix exists to exercise the degradation paths most likely to break silently (retained item 150) [SRC-B §13.5]. Two entries are non-negotiable: `TERM=dumb` and `LC_ALL=C` — the paths hit on rescue shells and CI runners, precisely where an ops dashboard is needed (DS:TEST-030). The matrix crosses implementation, platform, terminal, locale, and color axes at the points where behavior actually diverges, not the full cartesian product.

**Table 15.21 — CI matrix**

| Axis | Values | Notes |
|---|---|---|
| Implementation | AVUI/C++ (per [file 11] build targets), AVUI/Python | Both run the shared corpus (below) |
| OS | Linux (current LTS), macOS (current), Windows (current) | Windows first-class per AVUI-PORT-001 |
| Language floor | C++17 (plus C++20/23 feature-macro configurations), Python 3.11 and newer supported versions | D-04, D-21; free-threaded Python allowed-to-fail initially |
| `TERM` | `xterm-256color`, `tmux-256color`/`screen`, `linux`, `vt100`, `dumb` | `TERM=dumb` mandatory (AVUI-PORT-005) |
| Locale | `C`, `C.UTF-8`, `en_US.UTF-8`, one wide-character locale (e.g. `ja_JP.UTF-8`) | `LC_ALL=C` mandatory (AVUI-PORT-006) |
| Color | truecolor, 256, 16, mono (`NO_COLOR`) | Feeds AVUI-A11Y-002/007 golden corpora |

The shared C++/Python corpus obligation realizes N-07 and D-34: both implementations run the same headless scenarios, configuration files, golden display lists, Unicode corpus, parser corpus, and acceptance tests, with differences permitted only as machine-readably declared entries in the capability profile ([file 10, §11.8.3]). The corpus artifacts — display-list goldens, Unicode width/grapheme cases, parser totality cases, config validation cases, acceptance scenarios — live as implementation-neutral files so neither implementation owns the expected outputs; file 15's parity gate consumes the results.

**Table 15.22 — Normative requirements: CI matrix and shared corpus**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-010 | CI MUST include `TERM=dumb` and `LC_ALL=C` entries exercising the degradation paths of Table 15.17. | CI matrix entry; Delivery-pipeline inspection | core-1.0 | retained items 149, 150; DS:TEST-030 |
| AVUI-TEST-011 | CI MUST cover the axis values of Table 15.21 for both implementations, including Windows first-class entries and mono-color profiles. | CI matrix entry; Build-matrix verification | core-1.0 | retained items 149, 150; D-11 |
| AVUI-TEST-012 | C++ and Python MUST run the same implementation-neutral corpus — headless scenarios, config files, golden display lists, Unicode and parser corpora, acceptance tests — with differences only as capability-profile declarations. | Conformance parity suite; Traceability-matrix audit | core-1.0 | N-07; D-34; N-61 |
| AVUI-TEST-013 | Shared-corpus expected outputs MUST be implementation-neutral artifacts; neither implementation MAY own the golden source of truth. | Delivery-pipeline inspection; Specification review | core-1.0 | N-07; C-01 |

#### 15.5.3 Governance artifacts

Verification is only as good as its traceability (retained item 153). Four artifact classes bind this chapter into the governance loop of [file 00]. **Requirement IDs**: every normative row here follows the grammar, five-field format, verification-method registry, and provenance rules of [file 00, §1.1.3 and §1.3.1]; IDs are tombstoned after publication. **ADRs**: reopening any decision or correction this chapter applies (D-11, D-20, D-23, D-32, D-33, D-34, C-12, and the ratifications [RAT §4, §10]) follows the ADR process of [file 00, §1.2.3], including same-change-set traceability-matrix updates. **Traceability matrix**: [file 15] consolidates every canonical ID with its provenance and at least one acceptance scenario or verification artifact; "code exists" is not verification. **Provenance labels and release checklists**: source-derived claims carry `[SRC-A]`/`[SRC-B]`/`[SRC-C …]`/`[RAT §n]` labels per [file 00, §1.1.2], and the release qualification checklist of §15.5.1, the security review checklist, and the conformance parity checklist are expanded in [file 16, §17.5.2] with per-item requirement-ID references — checklists collect, they never introduce, normative content.

**Table 15.23 — Normative requirements: governance artifacts**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-014 | Every requirement row in this chapter MUST trace to approved provenance per [file 00, §1.3.1] and MUST appear in the [file 15] traceability matrix with at least one verification artifact. | Traceability-matrix audit | core-1.0 | retained item 153 |
| AVUI-TEST-015 | Changes reopening decisions applied by this chapter MUST follow the ADR process of [file 00, §1.2.3], including same-change-set matrix updates and deprecation of affected IDs. | Specification review (at change time); Traceability-matrix audit | core-1.0 | retained item 153 |
| AVUI-TEST-016 | Release checklists MUST reference requirement IDs per item and MUST NOT introduce normative content beyond the chapters they collect. | Specification review | core-1.0 | retained item 153; [file 16, §17.5.2] cross-reference |

#### 15.5.4 Risk register

The risk register is a living governance artifact: it consolidates the top cross-cutting risks — security, portability, parity, schedule — with likelihood, impact, mitigation, and residual disposition, and is reviewed at each release gate as part of the §15.5.1 checklist (item 10). It inherits the legacy register [SRC-B §18] re-scoped to the approved dual-language architecture; mechanism-level risks remain owned by their chapters.

**Table 15.24 — Risk register**

| # | Risk (class) | Likelihood | Impact | Mitigation | Residual |
|---|---|---|---|---|---|
| R1 | Terminal escape or secret leakage through untrusted text into frames, errors, logs, or audit (security) | Medium | High | B3 sanitization (AVUI-SEC-003); redaction-before-write at all sinks (AVUI-SEC-006/018); hostile-text and secret-injection sweeps in CI (AVUI-REL-008) | Low |
| R2 | Trust elevation confusion: users run unknown configs as trusted, or command-declaring configs surprise operators (security) | Medium | High | Default restricted/inspect-only posture (D-20, AVUI-SEC-011); executable-artifact classification displayed pre-execution (AVUI-SEC-012); documented non-protections (AVUI-SEC-009) | Low |
| R3 | External-agent confused deputy or prompt injection via tool output (security) | Medium | High | Deny-by-default grants and consent routing (D-32/33, AVUI-CTL-021/022); threat-to-mitigation mapping of Table 15.11 reviewed per release (AVUI-SEC-023) | Medium — agent-side model behavior is out of scope (T2) |
| R4 | Width/grapheme mismatch with emulators misaligns frames (portability) | High | Medium | UAX #11 tables with reviewed dependencies (D-22); absolute cursor positioning per run; pseudo-terminal fidelity suite (AVUI-TEST-005); `--ascii` fallback | Low |
| R5 | Degraded paths (`TERM=dumb`, `LC_ALL=C`, SSH/tmux, Windows legacy console) rot silently (portability) | Medium | Medium | Mandatory CI entries (AVUI-TEST-010/011); degradation contract of AVUI-PORT-002..006; Windows first-class tiering (D-11) | Low |
| R6 | C++/Python behavioral divergence undermines parity (parity) | Medium | High | Shared implementation-neutral corpus and conformance suite (D-34, AVUI-TEST-012/013); differences only as capability-profile declarations (N-61); parity gate in [file 15, §16.2.2] | Medium — gated before stable 1.0 |
| R7 | Performance ceilings missed on one implementation, especially Python frame costs (parity/schedule) | Medium | Medium | Conservative workload-scaled ceilings (RAT §10); measured stages with regression gates (AVUI-PERF-005); optional C++ core for Python ([file 12, §13.1.2]); provisional baselines marked until measured | Medium |
| R8 | Resource exhaustion via floods: events, provider firehose, pathological Unicode/regex/selectors (security/reliability) | Medium | High | Bounded-everything rule (AVUI-SEC-004, AVUI-PERF-007); per-row regex budgets; selector complexity bounds ([file 08, §9.2.2]); soak and flood injection (AVUI-TEST-007) | Low |
| R9 | Subprocess churn leaks descriptors or zombies (reliability) | Medium | High | Process groups/job objects and reaping ([file 06, §7.3.2]); fd-stability soak assertions (AVUI-TEST-007) | Low |
| R10 | Terminal left corrupted after a crash (reliability) | Low | High | Layered restoration across the §15.1.3 exit paths (AVUI-REL-011..015); emergency handler and reset tool (AVUI-REL-014) | Very low |
| R11 | Scope creep toward a terminal emulator or full CSS (schedule) | Medium | High | Ratified non-goals D-17/D-24 with ADR cost for reopening ([file 00, §1.2.3]); roadmap gates in [file 15, §16.3] | Low |
| R12 | Config schema churn breaks user documents (schedule/adoption) | Medium | Medium | Versioned schema with migrations and deprecation policy ([file 07, §8.2.4]); migration tooling in [file 15, §16.5] | Low |
| R13 | MCP/AHP baseline drift: protocol revisions break adapters mid-release (schedule) | Medium | Medium | Pinned baselines MCP 2026-07-28 / AHP 0.8.0 [RAT §3]; adapters isolated behind the protocol-neutral control plane (D-28); conformance suites run per revision | Medium |
| R14 | Malicious plugin or package substitution, or compromise of a framework dependency (supply chain) | Medium | High | Plugin discovery allowlists with handler resolution confined to declared plugin paths, never world-writable directories (AVUI-SEC-007); SBOM and origin/version metadata on released binaries, bindings, and the Python distribution, with optional hash/signature verification (AVUI-SEC-020); dependency registry with purpose rationale, pinned supported version ranges, license review, and security-update policy (AVUI-SEC-022) | Medium — hash/signature verification is performed outside core, so endpoint verification discipline remains an operator responsibility |

**Table 15.25 — Normative requirements: risk register**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-017 | The risk register MUST be maintained as a living artifact covering security, portability, parity, and schedule risks with likelihood, impact, mitigation, and residual disposition, and MUST be reviewed at every release gate. | Threat-model or risk analysis; Delivery-pipeline inspection | core-1.0 | retained item 153; [SRC-B §18] |
| AVUI-TEST-018 | Each mitigation claimed in Table 15.24 MUST resolve to requirement IDs or chapter mechanisms; aspirational mitigations without a normative anchor MUST NOT be claimed. | Traceability-matrix audit; Specification review | core-1.0 | retained item 153 |

### 15.6 Version History

| Version | Date | Status | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | draft | Initial drafting of chapter 15: error taxonomy and boundaries with structured error context schema (`avui.error/v1`); terminal-restoration completeness obligations; baseline security rules, trust-profile permission matrix with unified capability vocabulary, capability policy engine, sandbox/secret/SBOM/audit security, and MCP/AHP threat model; accessibility and internationalization requirements; unified performance target table with C++/Python columns and provisional-ceiling staging per [RAT §10]; portability degradation/support matrix; verification strategy, CI matrix with `TERM=dumb`/`LC_ALL=C`, shared-corpus obligations, governance artifacts, and risk register; release qualification checklist skeleton for [file 16] expansion. Review revision pass 1: corrected the Table 15.1 provider-row binding-error-policy citation to [file 06, §7.6.4]; harmonized provider FSM state casing with [file 06] (`DEGRADED`/`FAILED`, including the Schema 15.1 example); added the static-gates verification layer (typing, lint, architecture, coverage, schema gates) to Table 15.19 with normative row AVUI-TEST-019; added supply-chain risk row R14 (malicious plugin/package substitution, dependency compromise) to Table 15.24 anchored to AVUI-SEC-007/020/022; aligned AVUI-REL-010 production clipping with [file 04, §5.2.4] (clipped and counted, surfaced through diagnostics); corrected the O(1) ID-lookup citation to [file 08, §9.3.1] (AVUI-TAG-014); replaced the `[file 01, P-7]` reference with the section anchor [file 01, §2.1.2, Table 2.1 P-7]. | AVUI-REL-001…015; AVUI-SEC-001…025; AVUI-A11Y-001…007; AVUI-I18N-001…004; AVUI-PERF-001…008; AVUI-PORT-003…009; AVUI-TEST-001…019 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | draft | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (5 rows: non-parenthesized trailing qualifiers moved into parentheses; `Backend conformance suite on Windows` → `Backend conformance suite (Windows)`; `Specification review at change time` → `Specification review (at change time)`). No normative statement, applicability, or provenance changed. | AVUI-A11Y-002, AVUI-A11Y-007, AVUI-PORT-004, AVUI-PORT-009, AVUI-TEST-015 | integration swarm / orchestrator |
