## 11. External Agent Control: MCP and AHP

**Document control:** version `1.0.0-draft.1`; status: draft; master file `10-agent-control-protocols.md` of the 17-file Markdown master set; depends on files 02 (`avui://` address grammar, addressable object classes), 03 (runtime queue, single-writer invariant, framed envelope, lifecycle machines), 04 (commands, normalized events, overlay stack), 07 (declarative enablement keys, trust stances, named profiles), 08 (tag queries, selection sets), and 09 (approval overlay, agent sessions); feeds files 11 and 12 (language realizations and parity), 13 (audit-log storage, record/replay mechanics), 14 (threat model, redaction policy, trust-profile permission matrix), 15 (conformance and acceptance), and 16 (republished schemas).

- **Last change:** 2026-09-01 — initial draft.
- **Change summary:** specified the opt-in gating and non-goals of the MCP/AHP feature layer (§11.1); owned the protocol-neutral control plane, the MCP/AHP concept mapping (Table 11.1), and the shared agent session lifecycle FSM (Tables 11.2–11.3) with per-transition cleanup obligations; owned the versioned operation envelope (Schema 11.1) and the operation catalog with side-effect levels, capabilities, idempotency, timeouts, cancellation, and result schemas (Table 11.5); specified the MCP adapter (server mode, 2026-07-28 capability discovery, client mode) and the AHP adapter (embedded-host mode, client mode, AHP 0.8.0 multi-client authority model) with the AHP reconnect worked example; owned the transport matrix (Table 11.9), the capability grant matrix (Table 11.11), consent routing with the MCP tool-invocation approval worked example, the audit record schema (Schema 11.2), the introspection UI, protocol record/replay, and the cross-language capability profile (Schema 11.3).
- **Affected canonical requirement IDs:** AVUI-CTL-008…025, AVUI-MCP-001…015, AVUI-AHP-001…015.
- **Reviewer / approver:** writing swarm / orchestrator per [file 00, §1.3.2].

This chapter defines how external AI agents observe and operate an AVUI application through two optional protocol adapters — MCP (Model Context Protocol) and AHP (Agent Host Protocol) — over one protocol-neutral control plane [SRC-C D-28, D-29, D-30]. The ownership boundaries are explicit [RAT §4]. File 02 owns the `avui://` address grammar and the addressable object classes; this chapter binds operations to those addresses without redefining the grammar. File 09 owns the approval/permission overlay as a user-facing mechanism; this chapter owns external-agent capability checks, consent routing into that overlay, protocol-specific operation semantics, and protocol audit event meanings. File 13 owns audit-log storage, retention bounds, record/replay mechanics, and inspector plumbing; file 14 owns the normative threat model, trust-profile permission matrix, redaction policy, resource limits, and risk register. The declarative enablement keys are owned by [file 07, §8.6.3]; this chapter owns their runtime semantics [RAT §8]. MCP and AHP are `optional-capability` [RAT §2]: a conformant AVUI/C++ or AVUI/Python 1.0 build may ship with both adapters compiled out, and every requirement in this chapter applies only when the corresponding capability is enabled, except those governing the protocol-neutral control plane itself, which is shared with the `avui-host` binding mode of [file 03, §4.2.6]. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter continues the `AVUI-CTL-*` sequence after AVUI-CTL-001…007, owned by [file 01, §2.3.3] and [file 02, §3.5], and allocates the `AVUI-MCP-*` and `AVUI-AHP-*` areas.

Protocol baselines are pinned by ratification [RAT §3]: MCP specification **2026-07-28** (<https://modelcontextprotocol.io/specification/latest>) with optional, capability-declared compatibility with MCP 2025-11-25; AHP specification **0.8.0** dated 2026-08-17 (<https://github.com/microsoft/agent-host-protocol>), a pre-1.0 protocol tracked with SemVer negotiation and graceful degradation.

### 11.1 Scope, Gating, and Non-Goals

#### 11.1.1 MCP/AHP as an opt-in feature layer

External agent control is a feature layer, not core behavior [SRC-C N-46, D-27]. Three independent gates must all open before any adapter accepts a connection:

1. **Build gate.** AVUI/C++ gates the control plane behind build targets (for example `avui-control`, `avui-mcp`, `avui-ahp` CMake targets); AVUI/Python gates it behind extras/plugins (for example `avui[mcp]`, `avui[ahp]`). A minimal embedded build links none of them, and the core runtime has no compile-time or load-time dependency on any adapter. Removing the layer changes no core semantics: the runtime queue, lifecycle machines, rendering pipeline, and declarative loader of files 03, 04, and 07 are identical with and without it.
2. **Declaration gate.** The application author explicitly enables an adapter in the `control` section of the declarative document or through the equivalent imperative API; validation of those keys against the selected profile and trust stance is owned by [file 07, §8.6.3]. A document that declares no enable block exposes no control surface, and a profile that admits no control plane makes the block a validation error.
3. **Runtime consent gate.** The user may independently enable, disable, or revoke a running adapter session through the introspection UI of §11.8.1; author enablement is an upper bound, not an obligation to serve.

Defaults are unambiguous: `control.mcp.enabled` and `control.ahp.enabled` default to `false`; no installer, scaffolding template, or profile preset turns them on silently. Independent removability is a packaging property verified at build time (AVUI-CTL-009): the minimal embedded profile of [file 07, §8.4.1] compiles and passes its conformance suite with the layer absent, and the full build exposes the adapters only behind the gates above.

#### 11.1.2 No ambient agent authority

Enabling MCP or AHP grants an agent exactly the authority enumerated by its scoped capability grants (§11.7.1) over exactly the application that exposed the adapter — and nothing else [SRC-C N-62]. In particular, enablement alone never grants access to unrelated applications, the host filesystem, networks, credentials or secret stores, other terminal sessions, or other AVUI applications running on the same machine or user account. The adapter process boundary is not an authority boundary: an agent connected to application A cannot enumerate, address, or influence application B, because `avui://` addresses are scoped to a single Application instance ([file 02, §3.5.2]) and the control plane resolves them only within the exposing application's registry.

Cross-application access, where a deployment genuinely needs it, requires an explicit broker or session bus — a separate component with its own grant model, its own audit trail, and its own threat-model entry in [file 14, §15.2.5]. Such a broker is outside the 1.0 scope of this specification; the design constraint recorded here is that nothing in the control plane pre-authorizes it, and no capability grant defined in §11.7.1 implies broker membership. Confused-deputy resistance — the property that an agent cannot launder authority through the application it controls — is analyzed in [file 14] against the capability checks defined here.

### 11.2 Protocol-Neutral Control Plane

#### 11.2.1 The stable internal control API

Before any protocol adapter exists, AVUI defines a stable internal control API over the ordinary architecture [SRC-C N-47, D-28]. The API covers every addressable object class of [file 02, Table 3.9] — applications, sessions, views, overlays, widgets, providers, models, bindings, commands, selection sets, tags, snapshots, approvals, diagnostics, and the semantic/accessibility tree — plus the focus, layout, and audit-event projections the control plane exposes over those classes: focus state is read through `get`/`inspect` and mutated through `focus.set`, layout geometry is read through `inspect`, and the audit tail is read through the introspection surfaces of §11.8.1, none of them constituting separate addressable classes. Each class is reachable through its `avui://` address and the operation catalog of §11.3.2; there is no second, privileged interface. MCP and AHP are adapters that translate their wire formats into control-plane operation envelopes — never back doors, never parallel state channels, and never holders of authority the internal API does not also expose (AVUI-CTL-011). The same rule binds internal consumers: the CLI `inspect` command of [file 07, §8.6.1], the inspector of [file 13], and the out-of-process `avui-host` mode of [file 03, §4.2.6] all use the same envelope and the same capability checks, differing only in transport and trust stance.

Two invariants make the API safe to expose. First, every operation that mutates state is delivered through the central runtime queue of [file 03, §4.4.1] and applied by the single writer; adapter code never touches the widget tree, the focus registry, or the canvas directly (AVUI-CTL-012). Second, every operation passes the same capability check and the same consent routing regardless of which adapter — or which internal consumer — issued it, so an agent gains nothing by choosing one protocol over another.

**Table 11.1 — MCP/AHP concept mapping onto the protocol-neutral control plane**

| Control-plane concept | MCP adapter surface | AHP adapter surface |
|---|---|---|
| Read-only context (semantic tree, widget state, diagnostics) | MCP *resources* (§11.4.1) | Host channel snapshots (§11.5.1) |
| Commands and controlled mutations | MCP *tools* | Ordered *actions* submitted to host channels |
| Reusable operator workflows | MCP *prompts* | Host-defined workflow channels (application-declared) |
| Subscriptions / change feeds | `watch` results as list-changed and custom notifications | Ordered action stream after snapshot catch-up |
| Approvals and consent | Operation routed to approval overlay [file 09, §10.3.1]; tool result reports decision | Action held pending consent; reducer applies only after approval |
| Capability token / grants | Per-request capability metadata (§11.4.2) | Grants negotiated at initialize; enforced per action |
| Audit events | Structured errors + audit records (§11.7.3) | Action-log audit records with reconciliation outcome |
| Agent session | Stateless self-contained requests correlated by client identity (§11.4.2) | Persistent channel connection with reconnect state (§11.5.3) |

The mapping is many-to-one onto the control plane: neither adapter may introduce a concept with no control-plane counterpart, and any MCP- or AHP-specific extension is declared in the capability profile of §11.8.3 rather than silently widening the model.

#### 11.2.2 Agent session lifecycle state machine

Both adapters share one session lifecycle, so consent, audit, introspection, and cleanup behave identically regardless of protocol. A session represents one authenticated external client relationship; MCP's stateless request model still yields a session per connected client identity (§11.4.2), and AHP's persistent connection maps one-to-one.

**FSM: agent session lifecycle.** Six states: `CONNECTING`, `NEGOTIATING`, `ACTIVE`, `PAUSED`, `QUARANTINED`, `DISCONNECTED`.

**Table 11.2 — Agent session lifecycle states**

| State | Meaning | Cleanup obligation on entry |
|---|---|---|
| `CONNECTING` | Transport accepted; client not yet authenticated. | Register bounded pre-auth resource allowance; start connect timeout (default 10 s). |
| `NEGOTIATING` | Authenticated; protocol version, capabilities, and grants under negotiation. | None beyond connect allowance; start negotiate timeout (default 10 s). |
| `ACTIVE` | Session may issue operations within its grants. | — (steady state). |
| `PAUSED` | Operator or policy suspended the session; operations are queued or rejected per policy, never executed. | Cancel in-flight cancellable operations; keep subscriptions registered but suspended; retain grants for possible resume. |
| `QUARANTINED` | Policy violation or anomaly detected; session isolated pending operator review. | Cancel all in-flight operations; revoke capability tokens; drop subscriptions; preserve audit evidence and pending-approval records for review. |
| `DISCONNECTED` | Terminal state; session ended. | Cancel remaining operations and scopes ([file 03, §4.4.2]); drop subscriptions; release transport; flush and close the session's audit segment; remove the session's pending approvals via `WITHDRAWN` ([file 09, Table 10.6]). |

**Table 11.3 — Agent session lifecycle transition matrix**

| From → To | Trigger | Guard | Emitted audit event |
|---|---|---|---|
| — → `CONNECTING` | Transport connection accepted (stdio spawn, HTTP stream, WebSocket, IPC port) | Adapter enabled; profile admits control plane | `session.connecting` |
| `CONNECTING → NEGOTIATING` | Authentication succeeded (§11.6.1) | Origin displayed to operator where UI exists | `session.authenticated` with origin identity |
| `CONNECTING → DISCONNECTED` | Auth failure, transport failure, or connect timeout | — | `session.rejected` with reason |
| `NEGOTIATING → ACTIVE` | Version/capability agreement reached; initial grants issued | Negotiated version within supported set (§11.4.2, §11.5.3) | `session.active` with negotiated versions and grant set |
| `NEGOTIATING → DISCONNECTED` | No compatible version, refused grants, or negotiate timeout | — | `session.rejected` with reason |
| `ACTIVE → PAUSED` | Operator pause via introspection UI; policy suspension | — | `session.paused` |
| `PAUSED → ACTIVE` | Operator resume | Session not quarantined | `session.resumed` |
| `ACTIVE`/`PAUSED → QUARANTINED` | Repeated capability denials, malformed-envelope flood, redaction bypass attempt, or operator quarantine | Policy thresholds of [file 14] | `session.quarantined` with evidence reference |
| `QUARANTINED → DISCONNECTED` | Operator review decision or quarantine timeout | Operator review recorded | `session.disconnected` with `via: quarantine-review` |
| `ACTIVE`/`PAUSED`/`QUARANTINED → DISCONNECTED` | Client goodbye, transport loss, operator disconnect, application shutdown | — | `session.disconnected` with reason |

Every transition is explicit and auditable: the emitted audit events carry the session ID, the client identity negotiated at `NEGOTIATING`, the reason, and the session's monotonic sequence number, correlated by trace ID to the records of §11.7.3 (AVUI-CTL-013). Cleanup obligations attach to states, not to the path that reached them, so transport loss, operator action, and application shutdown converge on identical teardown (AVUI-CTL-014); the application-shutdown path runs inside the aggregated cleanup of [file 03, §4.3.3] and never blocks the 2 s graceful-shutdown budget of [file 14, §15.4] (forward reference) beyond best-effort transport close.

**Table 11.4 — Normative requirements: scope, gating, control plane, and sessions**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-008 | The MCP and AHP adapters MUST be disabled by default, MUST require explicit enablement by the application author and/or user before any connection is accepted, and MUST be independently removable such that a minimal embedded build contains no adapter code. | Build-target inspection; Specification review | optional-capability | [SRC-C N-46, D-27] |
| AVUI-CTL-009 | AVUI/C++ MUST gate the control-plane layer behind distinct build targets and AVUI/Python MUST gate it behind extras/plugins; the core runtime MUST NOT have a compile-time or load-time dependency on either adapter. | Build-target inspection; Packaging/install test in CI | core-1.0 | [SRC-C N-46, D-27] |
| AVUI-CTL-010 | Enabling MCP or AHP MUST NOT grant access to unrelated applications, host filesystems, networks, credentials, other terminal sessions, or other AVUI applications beyond the scoped grants of §11.7.1; cross-application access MUST require an explicit broker/session bus with its own grants. | Threat-model or risk analysis; Protocol conformance test (cross-application reachability probe) | optional-capability | [SRC-C N-62] |
| AVUI-CTL-011 | The protocol-neutral control API MUST cover all addressable object classes of [file 02, Table 3.9]; MCP and AHP MUST be implemented as adapters translating into control-plane operation envelopes, and MUST NOT access runtime state through any other interface. | API surface inspection; Specification review | core-1.0 | [SRC-C N-47, D-28]; [RAT §3] |
| AVUI-CTL-012 | Every control-plane operation that mutates state MUST be delivered through the central runtime queue and applied by the single writer per [file 03, §4.2.1]; adapter code MUST NOT mutate the widget tree, focus registry, or canvas directly. | Specification review; Unit or property test (queue-mediated mutation corpus) | core-1.0 | [SRC-C N-47, D-28]; C-03 |
| AVUI-CTL-013 | Both adapters MUST implement the agent session lifecycle of Tables 11.2–11.3; every transition MUST emit the named audit event carrying session ID, client identity, reason, and session sequence number. | Protocol conformance test (session FSM corpus) | optional-capability | [SRC-C N-47, N-58] |
| AVUI-CTL-014 | Session cleanup obligations MUST attach to states per Table 11.2, MUST be idempotent under repeated teardown, and MUST execute identically for transport loss, operator action, quarantine, and application shutdown, including withdrawal of the session's pending approvals. | Unit or property test (teardown idempotence); Soak, fuzz, or failure-injection run | optional-capability | [SRC-C N-47, N-58]; [RAT §6] |

### 11.3 Addressing and Operation Envelope

#### 11.3.1 Address binding and the versioned operation envelope

Operation targets are `avui://` addresses exactly as defined by [file 02, §3.5]: Schema 3.1 is the grammar, Table 3.10 the allowed chains, and the one-pass codec with canonical comparison form governs equality (AVUI-CTL-004, AVUI-CTL-007 cross-references). This chapter adds no addressing rules of its own. Three operational consequences matter here. First, addresses are run-scoped renewable capabilities ([file 02, §3.5.2]): an expired or unresolvable address is a normal outcome, answered with the structured error `address.unresolvable` carrying the failing address and its class, never with a silent fallback to structural paths. Second, percent-decoding happens exactly once at the control-plane boundary; adapters never re-encode or re-decode segments. Third, adapters validate that an address's class chain admits the requested operation — for example `watch` on a `snapshot` address is rejected because snapshots are immutable once committed — using the target-class column of Table 11.5.

Every control-plane invocation, from any adapter or internal consumer, is carried in one versioned operation envelope [SRC-C N-48].

**Schema 11.1 — Control-plane operation envelope (`avui.control/v1`)**

```json
{
  "envelope": "avui.control/v1",
  "id": "op-01JZK4M6T4",
  "method": "property.set",
  "target": "avui://app/notes/view/main/widget/status-line",
  "arguments": { "property": "text", "value": "synced" },
  "capabilityToken": "capt_9f2c…",
  "traceId": "trc_77aa01…",
  "sessionId": "ses_3c19…",
  "timeoutMs": 5000,
  "cancellationToken": "cnl_b51e…",
  "idempotencyKey": "agent-42/retry-3"
}
```

Field contract: `envelope` (string, required) is the envelope schema version; versions are additive within `v1`, and a receiver rejects an unknown major version with `envelope.unsupported-version` naming the supported set. `id` (string, required) is unique per issuing session. `method` (string, required) names an operation from Table 11.5. `target` (string, required) is the `avui://` address; `list` and `inspect` may address the bare application scope. `arguments` (object, required, may be empty) is validated against the operation's argument schema before any capability check result is acted on. `capabilityToken` (string, required for all operations except `inspect` and `list` under the inspect-only baseline) is an unforgeable, session-bound token issued at negotiation time; tokens carry the grant set, the session ID, and an expiry, and are revocable at session teardown. `traceId` (string, required) correlates the operation across audit records, transcript/tool-call records of [file 09], and diagnostics. `sessionId` (string, required for adapter-issued envelopes) binds the envelope to the Table 11.2 session; internal consumers use the reserved session `internal`. `timeoutMs` (integer, optional) overrides the catalog default of Table 11.5 within the operation's declared bounds; exceeding the bound clamps to the bound. `cancellationToken` (string, optional) names a cancellation scope per [file 03, §4.4.2]; cancelling the token requests cooperative cancellation with the semantics of the operation's cancellation column. `idempotencyKey` (string, optional) deduplicates retries of non-idempotent operations: a duplicate key within the session returns the recorded first result without re-execution.

Envelope versioning is deliberately conservative (AVUI-CTL-016): unknown fields are ignored by receivers, new operations join the catalog additively, and removing an operation or tightening a result schema requires a new envelope major version. The maximum serialized envelope size is bounded (default 256 KiB, with per-operation overrides declared in the Table 11.5 entry and the capability profile; the bounds are resource limits of [file 14]) and oversized envelopes are rejected before argument parsing.

#### 11.3.2 Operation catalog

Table 11.5 is the closed 1.0 operation catalog [SRC-C N-48]. Side-effect levels form a four-step taxonomy: **S0 read** (no state change, safe to cache and retry), **S1 ui-local** (changes only operator-local presentation state: focus, scroll offset, selection), **S2 mutating** (changes application-authoritative state: validated properties, bindings, provider schedules, approval decisions), **S3 critical** (destructive, process-spawning, or data-egress effects: command execution, input injection, snapshot restore, lifecycle control, model export, validated configuration reload). The level drives consent routing (§11.7.2): S0 and S1 execute under their grants alone; S2 requires its grant and routes through the approval overlay when policy marks the target sensitive; S3 always routes through the approval overlay unless a remembered grant at compatible scope applies (AVUI-CTL-018).

**Table 11.5 — Control-plane operation catalog**

| Operation | Target classes | Side-effect level | Required capability | Idempotent | Default timeout (bounds) | Cancellation | Result schema |
|---|---|---|---|---|---|---|---|
| `inspect` | any addressable class | S0 read | none (inspect-only baseline) | yes | 2 s (0.5–10 s) | immediate | `InspectionReport` (class, ID, summary, child addresses) |
| `list` | application, view, overlay, provider, model, command, tag, selection, snapshot scopes | S0 read | none (baseline); membership filtered by grant set | yes | 2 s (0.5–10 s) | immediate | `AddressPage` (addresses, cursor for pagination) |
| `get` | widget, provider, model, binding, command, selection, approval, diagnostic, semantree | S0 read | `state.read` (semantree: `tree.read`) | yes | 2 s (0.5–10 s) | immediate | `ObjectState` (typed per class) |
| `watch` | view, widget, provider, model, selection, tag, semantree | S0 read | as `get`, per watched class | yes (subscribe/renew) | subscription lifetime; renew ≤ 60 s | cancel token ends stream | `ChangeEvent` stream (sequence, diff, generation) |
| `command.invoke` | command | S3 critical | `command.invoke` (safe-declared commands) or `provider.exec` | no (use `idempotencyKey`) | 30 s (1–300 s) | cooperative; interruption reported | `CommandResult` (terminal status, correlation, value/diagnostic) |
| `property.set` | widget | S2 mutating | `property.write` | yes for same (property, value) | 5 s (0.5–30 s) | pre-dispatch only | `PropertySetResult` (applied value, validation diagnostics) |
| `focus.set` | view, widget | S1 ui-local | `property.write` | yes | 2 s (0.5–10 s) | pre-dispatch only | `FocusResult` (focused address, prior focus) |
| `selection.apply` | selection, view, widget | S1 ui-local | `property.write` | yes | 2 s (0.5–10 s) | pre-dispatch only | `SelectionResult` (applied ranges, member count) |
| `scroll.to` | view, widget | S1 ui-local | `property.write` | yes | 2 s (0.5–10 s) | pre-dispatch only | `ScrollResult` (offset, anchor) |
| `input.inject` | view, widget | S3 critical | `input.inject` | no | 5 s (0.5–30 s) | pre-dispatch only | `InputResult` (normalized events delivered, target) |
| `provider.refresh` | provider | S2 mutating | `provider.exec` | yes (coalesced) | 10 s (1–60 s) | cooperative | `ProviderResult` (run ID, status, diagnostics) |
| `binding.update` | binding | S2 mutating | `property.write` | yes | 5 s (0.5–30 s) | pre-dispatch only | `BindingResult` (revision, re-evaluation outcome) |
| `model.export` | model, semantree, selection | S3 critical (egress) | `data.export` | yes | 30 s (1–120 s) | cooperative | `ExportResult` (format, size, redaction summary) |
| `snapshot.capture` / `snapshot.restore` | application, view | capture: S2 mutating (reads source state but creates a new addressable, application-authoritative snapshot object with retention and audit consequences); restore: S3 critical | `data.export` (capture); `lifecycle.control` (restore) | capture yes; restore no | 60 s (5–300 s) | cooperative | `SnapshotRef` / `RestoreResult` (snapshot address, restored generation) |
| `approval.decide` | approval | S2 mutating | `approval.manage` | yes (first decision wins) | 2 s (0.5–10 s) | none (decision is atomic) | `ApprovalResult` (outcome, scope, trace ID) |
| `lifecycle.control` | application, view, session | S3 critical | `lifecycle.control` | no | 10 s (1–60 s) | pre-dispatch only | `LifecycleResult` (`action`, `from`, `to`; transition emitted by the target's lifecycle owner) |
| `config.reload` | application | S3 critical | `config.reload` | no (a provider-restart delta re-executes its restart; use `idempotencyKey`) | 60 s (5–300 s) | cooperative | `ConfigReloadResult` (generation, outcome, applied/rejected changes with classifications, diagnostics) |

`command.invoke` passes the envelope's `arguments` object directly through the
typed command declaration of [file 04, §5.6.7]; there is no second wrapper.
External invocation is deny-by-default metadata on each public command or
declarative alias: `local` (the default, not agent-invocable), `safe` (requires
`command.invoke` scoped to the public command ID), or `provider` (requires a
named live provider and `provider.exec` scoped to that provider's canonical
address). Alias exposure is explicit on the outer public alias and is never
inherited implicitly from another alias or its target. Admission resolves
fixed alias arguments, validates the final command schema, and redacts every
field marked sensitive before audit or consent presentation; execution repeats
the exposure/schema check on the runtime writer and invokes the existing
command router with the envelope trace ID, selected view, active focus scope,
and currently focused widget. A changed/withdrawn exposure or provider is a
fail-closed rejection.

The protocol result is exactly `{ "status": "completed"|"failed"|"cancelled"|
"disabled", "correlationId": string, "value": exact-json|null,
"diagnostic": string|null }`. `value` is non-null only when supplied by a
completed handler; `diagnostic` is non-null only for failed, cancelled, or
disabled results. Serialized results are bounded by the control-envelope byte
limit. The router's internal `pending` state is never returned as a terminal
control result: the envelope remains active until `complete`/`cancel`, its
deadline, explicit cancellation, dispatcher close, or session teardown.
Explicit cancellation and deadline expiry call the command registry's
cooperative cancellation owner before reporting `operation.cancelled` or
`operation.timeout`, respectively. An `idempotencyKey` follows §11.3.1: equal
in-flight retries join the original invocation and completed retries return
the recorded first result without running the handler again; reusing a key for
a different method, target, or argument object is a validation failure.

`input.inject` accepts exactly `{ "events": [InputProjection, ...] }`, with
between 1 and 256 projections. An `InputProjection` contains exactly `type`,
`payload`, and `modifiers`; callers cannot supply sequence, time, source,
target, phase, handled/default-prevented state, or trace fields. `type` is one
of `input.key.pressed`, `input.text`, `input.paste`,
`input.mouse.pressed`, `input.mouse.moved`, `input.mouse.released`, or
`input.mouse.wheel`. `modifiers` is a sorted, duplicate-free subset of
`alt`, `ctrl`, `meta`, and `shift`. Payloads use the normalized file 04
shapes: key `{key,text,repeat}` (canonical chord, null text, boolean repeat),
text `{text}` (exactly one non-empty grapheme), paste
`{text,size,truncated}` (UTF-8 byte size equal to the text unless truncation is
declared, in which case it is no smaller), and mouse
`{x,y,button,delta_x,delta_y,capture}` (non-negative bounded cell coordinates,
closed button names, bounded integer deltas, and `capture: false`; pointer
capture remains router-owned). Non-wheel mouse deltas are zero; wheel events
use button `none` and at least one non-zero delta. The complete batch is
validated before queue admission and revalidated on the runtime writer.

The runtime stamps each projection through the application event emitter with
source `control:input` and the envelope trace ID, then passes it through the
ordinary input router. A selected-View target admits routing within that
View's current composition. A widget target is an exact authority boundary:
keyboard/text/paste require that widget to be focused, while each mouse event
must resolve to it through current/predicted pointer capture or physical hit
testing; the whole batch is scope-checked before its first event is delivered.
Another View, an absent router, a changed focus/hit target, or any malformed
projection fails closed without partial delivery. The exact result is
`{ "eventsDelivered": uint32, "target": canonical-address }`; the count is
the number of normalized events handed to the router, whether or not a widget
handler marks them handled. Because no command argument schema exists to
classify an injected keystroke, every non-null injected `text` field is
treated as sensitive and replaced in consent/audit projections; the audit
payload digest still commits to the original projection batch.

`binding.update` accepts exactly an empty arguments object. It does not edit
the binding declaration or replace binding topology; those changes remain part
of the validated configuration-reload transaction of [file 07, §8.3.4]. The
operation forces the exactly addressed live binding to read its current
direction-authoritative value and feed that value through the ordinary binding
queue, update mode, transform chain, target validation, backpressure, and
declared error policy of [file 06, §7.6]. A forward or two-way binding reads
its current provider last-good value, model path, or widget property. A
one-way-to-source binding reads its target and applies the existing write-back
path. Provider bindings with no retained good sample do not manufacture one.

`BindingResult` is exactly `{ "revision": uint64, "outcome": "queued"|
"applied"|"no-source-value"|"backpressured"|"disabled"|"failed" }`.
`revision` is the binding-local monotonic control re-evaluation attempt number,
starting at one; it is independent of provider sample sequence and model
version. `queued` means the current forward value entered the existing bounded
binding path, not that a later managed transform has already completed;
`applied` means reverse write-back completed synchronously; the other outcomes
report the named non-delivery condition without bypassing or weakening its
ordinary policy. Repeating the operation is idempotent with respect to bound
application state because it re-applies the same current authoritative value;
the attempt revision still advances for observability. External execution
requires `property.write` scoped to the exact binding address at admission and
again on the runtime writer.

`model.export` accepts exactly `{ "format": "csv"|"tsv"|"json"|"jsonl"|
"markdown"|"text", "destination": string, "scope":
"export-what-I-see"|"export-all", "force": boolean, "presentation"?:
canonical-widget-address }`. `destination` is normalized to an absolute file
path by the export service. `force: false` is a no-clobber request;
`force: true` is the scripted equivalent of explicit overwrite confirmation.
For a model target, `export-what-I-see` requires `presentation` so the caller
selects one exact live Table, ListView, or TreeView projection rather than
silently choosing among multiple widgets presenting the same model. The
presentation must present that exact model. `presentation` is prohibited for
`export-all`. Semantic-tree and named-selection targets do not accept a
presentation; their current live projections are the dataset for either
explicit scope, so the scope remains visible in authorization and audit even
when the resulting rows are equivalent.

The runtime captures the selected projection on the single writer, then the
bounded export service performs redaction, row-wise serialization, atomic file
commit, and cooperative cancellation on its worker executor. The exact result
is `{ "format": string, "sizeBytes": uint64, "rowCount": uint64,
"redaction": { "fieldsExcluded": uint64, "valuesRedacted": uint64 } }`.
External execution requires `data.export` scoped to the exact target at
admission and again immediately before capture. Every terminal attempt emits a
correlated `data.export` audit event in addition to the ordinary operation
result record.

`snapshot.capture` accepts exactly an empty arguments object. Its target is the
application or the currently active View. The runtime captures the applicable
declared persistence fields on the single writer, resolves every persisted
object to its stable ID, then commits the `avui.snapshot/v1` envelope through
the bounded atomic snapshot store on a worker. The exact result is
`{ "snapshot": canonical-snapshot-address }`. A committed snapshot is
immutable, retained as an addressable object according to the implementation's
declared retention bound, and emits a correlated `snapshot.capture` audit event.
External execution requires `data.export` scoped to the exact capture target at
admission and again immediately before the writer snapshot.

`snapshot.restore` accepts exactly `{ "snapshot":
canonical-snapshot-address }`; the snapshot address must belong to the same
application, remain retained, and have been captured for the exact application
or View target named by the envelope. Validation and migration run on a bounded
worker before any live value changes. Application of the already-validated
declared fields is one writer-serialized transaction: every prior value is
captured first, any failed application rolls back the attempted fields, and a
successful restore advances a positive application-local restore generation.
The exact result is `{ "snapshot": canonical-snapshot-address, "generation":
uint64 }`. External execution requires `lifecycle.control` scoped to the exact
restore target at admission and again immediately before execution; the S3
consent, deadline, cooperative-cancellation, and dedicated `snapshot.restore`
audit rules of this chapter apply. This explicit live control operation is
distinct from automatic startup restoration, whose pre-first-frame two-phase
timing remains governed by [file 13, §14.1.1].

`lifecycle.control` accepts exactly `{ "action": string, "reason"?: string }`;
an omitted reason becomes `"control lifecycle request"`, while an explicit
reason is non-empty bounded text of at most 1,024 Unicode scalar values. The
action set is target-specific and closed: applications accept `stop`; Views
accept `stop`; control sessions accept `pause`, `resume`, `quarantine`, and
`stop` (disconnect). Each action delegates to the existing lifecycle owner and
must traverse that owner's legal FSM edge and cleanup hooks rather than
mutating a state field directly. Stopping an application executes the complete
ordered shutdown of [file 03, §4.3.3]. Stopping a View terminates it only after
the host has unmounted or replaced its presentation; when it is the sole
mounted View, the host performs the containing application's ordered shutdown.
Session actions use the session FSM of Table 11.2, and an external session may
not lifecycle-control itself; transport-level self-disconnect remains the
adapter's normal teardown path. The exact result is `{ "action": string,
"from": UPPERCASE_STATE, "to": UPPERCASE_STATE }`, and success requires an
actual transition (`from != to`) plus the target owner's canonical transition
event. Open-ended application pause/resume is deliberately not synthesized:
application `RUNNING ⇄ SUSPENDED` remains the paired managed external-activity
contract of [file 03, §4.1.6]. Application restart likewise remains a host or
process-supervisor responsibility, while isolated View worker restart remains
owned by [file 03, §4.2.5]. A future control action for either behavior requires
a real owner and an additive envelope/catalog revision rather than a result
that merely claims a restart occurred.

`config.reload` applies a validated configuration change to the running application. Its target is the application scope only (`avui://app/{app}`) — there is no per-View or per-widget reload, because the unit of change is the validated document. It accepts exactly `{ "document": canonical-avui.app/v1-document, "documentDigest": "sha256:…", "allow": { "providerRestart": boolean, "viewRebuild": boolean } }`: `document` is the canonical serialization of the new configuration document — the same canonical form `avui config normalize` emits, with `--set` interpolation already applied — and `documentDigest` is the SHA-256 of that canonical serialization, letting the receiver reject a truncated or transcoded payload before validation. `allow.providerRestart` (default `false`) admits deltas classified `provider-restart` and `allow.viewRebuild` (default `false`) admits deltas classified `view-rebuild`; omitted keys equal `false`, and there is no way to admit a `restart-required` delta.

Validation is server-authoritative. The instance never trusts the client's validation verdict: it revalidates the received document through the same pipeline as [file 07, Table 8.8] under the instance's profile, trust stance, and roots, then computes the delta against its own running configuration and classifies every changed document path into exactly one of four closed classes — `live-safe` (applied in one transaction; no lifecycle transitions), `provider-restart` (only when allowed; the provider traverses the explicit `STOPPED → STARTING` re-start edge of [file 06, Table 7.3] with managed process-tree cleanup, last-good sample state cleared, bindings stale-until-first-sample), `view-rebuild` (only when allowed; the affected View is unmounted and rebuilt, focus inside it resets to its declared initial focus, and widgets outside it are untouched), and `restart-required` (always rejected with remediation naming restart; never applied). `view-rebuild` is deliberately whole-View granularity: cross-View reparenting changes the graph-reconstruction surface that [file 07, §8.3.4] reserves for restart and is classified `restart-required`. Application is one writer-serialized transaction (AVUI-CFG-023): every prior value is captured first, any failure during application rolls back the attempted fields and reports the structured error `config.reload.failed` (Table 17.16; category `config`, retryable after correction) with the instance left exactly as it was, and the application-local configuration generation advances only after a successful commit. Focus is held by stable ID across the delta; `live-safe` scheduling changes preserve freshness history and last-good samples; persistence declarations are `restart-required`, so snapshot semantics can never diverge mid-run; pending approvals are retained and revalidated at their ordinary dispatch point; watches on surviving addresses continue and a rebuilt widget with the same stable ID resumes its watch with a generation-change event; and the `on_reload` plugin hook of [file 13, Table 14.12] runs inside the transaction — a hook failure rejects the whole delta (its documented semantics are "reload rejected … prior state retained"), reported as a `rejected` outcome with a diagnostic naming the plugin, escalating to the `config.reload.failed` rollback path only if the abort itself cannot restore prior state.

The exact result is `ConfigReloadResult`: `{ "generation": uint64, "outcome": "applied"|"rejected", "applied": [ChangeReport], "rejected": [ChangeReport], "diagnostics": [LintReport] }`, where each `ChangeReport` is `{ "path": dot-path, "action": string, "classification": class, "detail": string }`. A rejected delta is a completed operation, not a failed one — the envelope result `status` is `completed` with the `ConfigReloadResult` as its value — because rejection is a deterministic, audited evaluation outcome. On `applied`, `applied` lists every change and `rejected` is empty; on `rejected`, the reverse (AVUI-CLI-006). Ordering is deterministic (canonical document path order, byte-wise on the dot-path), and the report is bounded: at most 4,096 change entries and 256 diagnostics per result, change-list overflow truncating deterministically with a final entry whose `detail` names the truncation count, `path` at most 1,024 bytes, and `detail` at most 256 single-line sanitized Unicode scalar values ([file 14, §15.1.2] rules). The arguments object is closed — an unknown `allow` member is a validation failure, not an ignored extension — and an arguments payload violating the operation schema or its bounds is answered `validation.failed` before any capability check result is acted on (§11.3.1). The per-operation envelope ceiling is 16 MiB (a declared override of the 256 KiB default, per [file 14, §15.2.1]) and the canonical document depth bound is 64.

Capability and consent follow the standard discipline, twice: the `config.reload` grant is checked at envelope dispatch (§11.7.1) and checked again on the runtime writer immediately before the application transaction — revocation between admission and application aborts with `capability.denied` before any mutation, and a transaction already committed is never half-reverted by a later revocation. For external agent sessions this is an S3 operation and routes through the approval overlay with a redacted delta summary (changed paths and classifications, never values derived from secrets). Every terminal attempt — applied, rejected, failed, denied — emits one correlated `config.reload` audit event (§11.7.3) whose `payloadDigest` commits to the pre-redaction received document; as with `data.export`, the stored record retains no raw document payload. Replay treats `config.reload` as a verified stub (§11.8.2): the recorded result is asserted against `ConfigReloadResult` and never re-applied to the replayed runtime.

`selection.apply` replaces the target's current selection and has the exact
argument shape `{ "ranges": [Range] }`, bounded to 4,096 ranges; an empty
array clears selection. List/tree ranges are `{ "key": exact-json }`. Table
ranges follow the widget's active selection mode and are either
`{ "row": exact-json }` or `{ "row": exact-json, "column": string }`.
Text-input ranges are `{ "start": uint32, "end": uint32 }` grapheme offsets;
text-area/text-view ranges are
`{ "start": { "lineId": uint64, "grapheme": uint32 }, "end": { "lineId":
uint64, "grapheme": uint32 } }`. Text widgets accept at most one ordered
range. Every referenced key, column, line, and grapheme boundary must exist;
validation failure leaves that widget's prior selection unchanged. A view
target selects the first selectable widget in base-view preorder and never an
overlay. A named selection-set target applies the same replacement in member
order with per-member failure isolation; dangling, non-selectable, or
range-incompatible members do not contribute to `memberCount`, and a non-empty
request that no live member accepts is a validation failure. `SelectionResult`
is exactly `{ "ranges": [Range], "memberCount": uint32 }`.

`scroll.to` has one closed cross-widget position contract. Its arguments are
exactly either
`{ "offset": { "row": integer[0, 2^63-1], "column"?: uint32 } }` or
`{ "anchor": exact-json, "column"?: uint32 }`; `row` is an absolute logical
vertical row, `column` is an absolute horizontal cell offset and defaults to
zero, and the implementation bound for `column` is 1,000,000 cells. The result
is `{ "offset": { "row": integer[0, 2^63-1], "column": uint32 }, "anchor":
exact-json|null }` after widget-specific clamping. List, table, and tree anchors
are their stable model keys; a text-view anchor is `{ "lineId": uint64,
"wrapRow": uint }`; a plain scroll-view has cell offsets but no stable record
anchor. A view target selects the first scrollable widget in base-view preorder
and never selects an overlay. An unavailable anchor or a target that is not
scrollable is a validation failure and leaves the prior position unchanged.

Two catalog rows lean on file 08 semantics: `watch` on a `tag` target re-evaluates the tag query of [file 08, §9.2] against the live tag index of [file 08, §9.3], and `watch`/`selection.apply` on a `selection` target operate on the named live and frozen selection sets of [file 08, §9.4].

Every operation's result schema is published as part of the control-plane JSON Schema set (republished in [file 16]) and is shared verbatim by both implementations per §11.8.3. Errors use the structured taxonomy `{ code, category, retryable, message, context? }` — the same shape as the structured error objects of the stable C ABI [RAT §7]; the normative error model behind it, including classification by scope, error boundaries, and the user-safe context schema, is owned by [file 14, §15.1] (forward reference). The closed 1.0 code set includes `address.unresolvable`, `capability.denied`, `consent.required`, `consent.denied`, `session.not-active`, `operation.timeout`, `operation.cancelled`, `validation.failed`, and `envelope.unsupported-version`; the AHP adapter adds `action.stale` (§11.5.3), the structured stale-action rejection that carries the current authoritative head sequence in its context and is retryable after the client rebases onto that head and resubmits.

**Table 11.6 — Normative requirements: addressing and operation envelope**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-015 | Every control-plane invocation MUST be carried in the operation envelope of Schema 11.1 with all required fields validated before execution; an unresolvable or expired target address MUST produce the structured error `address.unresolvable` and MUST NOT fall back to structural paths. | Schema validation test; Protocol conformance test | core-1.0 | [SRC-C N-48]; [RAT §3] |
| AVUI-CTL-016 | Envelope evolution MUST be additive within a major version: receivers MUST ignore unknown fields, operations MUST be added only additively, and removing an operation or tightening a result schema MUST require a new envelope major version. | Schema validation test (compat corpus); Specification review | core-1.0 | [SRC-C N-48] |
| AVUI-CTL-017 | Every operation in Table 11.5 MUST declare its side-effect level, required capability, idempotency, default timeout with bounds, cancellation semantics, and result schema; the catalog MUST be closed for 1.0 and extension MUST occur only through new envelope versions. | Specification review; Schema validation test | core-1.0 | [SRC-C N-48] |
| AVUI-CTL-018 | Side-effect levels MUST follow the four-step taxonomy S0/S1/S2/S3; S2 operations MUST route through the approval overlay when policy marks the target sensitive, and S3 operations MUST route through the approval overlay unless a remembered grant at compatible scope applies. | Protocol conformance test (consent-routing corpus); Acceptance scenario run | optional-capability | [SRC-C N-48, N-57, D-33] |

### 11.4 MCP Adapter

#### 11.4.1 MCP server mode

In server mode the application exposes itself as an MCP server so external agents can discover and operate it [SRC-C N-49, D-29]. The adapter publishes exactly three surfaces, each a projection of the control plane (Table 11.1):

- **Resources** are read-only context. The adapter exposes the semantic/accessibility tree, widget state, diagnostics, selection sets, and provider status as MCP resources whose content is produced by `get` and `inspect` envelopes under the `tree.read`/`state.read` grants. Resources never mutate; subscription to a resource is a `watch` envelope, and resource updates are delivered as MCP list-changed/content-changed notifications.
- **Tools** are commands and controlled mutations. Each application command the author marks as agent-exposable becomes an MCP tool whose invocation translates to a `command.invoke`, `property.set`, or other catalog envelope. Tool input schemas derive from the command's typed argument declaration of [file 04, §5.6.7]; tool results use MCP structured content with an explicit output schema wherever the catalog result schema applies, and always carry a human-readable text fallback so generic clients remain usable (AVUI-MCP-004).
- **Prompts** are reusable operator workflows: named, parameterized prompt templates (for example "triage failing provider" or "review pending approvals") authored by the application or the agent/REPL profile. Prompts are content, not authority: expanding a prompt yields messages; executing anything it describes still passes the capability and consent path.

No tool, resource, or prompt exists unless the corresponding control-plane object is addressable and the application author marked it agent-exposable. Discovery output is filtered by that author exposure, not by the session's current grant set: what the server publishes is author-chosen metadata (names, descriptions, input schemas), and an agent is deliberately allowed to enumerate an exposed tool it lacks the grant for, because requesting it is exactly what triggers the capability check and, where policy allows, the consent path of §11.7.2. Exposure never widens authority: invocation of any discovered surface passes the dispatch-time grant and consent checks of §11.7, resource *content* is produced only under the matching `tree.read`/`state.read` grant, and address enumeration through the `list` envelope remains membership-filtered by the grant set (Table 11.5), so an agent cannot use discovery to enumerate addresses or read content it may not access.

#### 11.4.2 MCP 2026-07-28 capability discovery

The adapter implements MCP specification **2026-07-28** as its baseline [RAT §3; SRC-C N-50]. The operative properties:

1. **Stateless self-contained requests.** Every request carries its own protocol-version and capability metadata; there is no ambient per-transport session handshake in the request path. The adapter's session FSM of §11.2.2 is therefore an *implementation* correlation — one session per authenticated client identity, keyed at transport accept — never a protocol requirement the client must satisfy.
2. **Discovery.** The adapter answers `server/discover` with server identity (application ID, AVUI implementation and version), supported protocol versions, and capability flags, followed by the author-exposure-filtered `tools/list`, `resources/list`, and `prompts/list` of §11.4.1. Pagination follows the MCP cursor model; every list response is deterministic for a fixed registry generation so conformance tests can diff them.
3. **Structured errors, cancellation, progress.** Tool and request failures map the control-plane error taxonomy of §11.3.2 onto MCP structured errors without loss of `code` or `retryable`. Long-running tools report progress notifications against the envelope's trace ID; MCP cancellation requests translate to cancellation-token signalling per Table 11.5.
4. **Honest declarations.** Tools that are destructive, long-running, or data-egressing (S2/S3 in Table 11.5) declare the corresponding MCP annotations (`destructiveHint`, `openWorldHint`, and friends) — but these annotations, like all tool descriptions, are presentation hints. They never lower the capability policy, never bypass consent routing, and never substitute for grants (AVUI-MCP-008): authorization derives exclusively from §11.7.

Optional compatibility with MCP 2025-11-25 is permitted only when declared in the capability profile (Schema 11.3) and negotiated per request; the compatibility path adapts 2025-11-25 clients onto the same stateless request handling and MUST NOT resurrect the removed session handshake or `Mcp-Session-Id` behavior as baseline behavior (AVUI-MCP-009). MCP extensions — tasks, MCP apps, and similar — are opt-in and are not required for the base adapter [RAT §3].

#### 11.4.3 MCP client mode

In client mode an agent/REPL-profile application consumes *external* MCP servers [SRC-C N-51, D-29]. External tools, resources, and prompts are imported through the provider/command/registry system of [file 06]: each external MCP server is registered as a provider; its tools surface as commands with typed argument schemas; its resources surface as provider-backed models; its prompts surface as workflow templates in the composer. Imported entries appear in the command palette and the tool-call inspector of [file 09] with two mandatory labels: **provenance** (server identity, transport, origin, and the MCP protocol version negotiated) and **risk** (the closed-set label `low`/`moderate`/`high` assigned by the capability policy, never copied from server-supplied annotations). External tool execution is a `command.invoke` under the profile's own trust stance and approval overlay — importing a server changes discovery, not authority. Server-supplied output is untrusted data: it enters the transcript as tool blocks subject to the ANSI-in-data policy of [file 04, §5.3.4] and the prompt-injection mitigations of [file 14, §15.2.5].

**Table 11.7 — Normative requirements: MCP adapter**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-MCP-001 | MCP server mode MUST expose read-only context exclusively as MCP resources produced by `get`/`inspect`/`watch` envelopes, and resources MUST NOT mutate application state. | Protocol conformance test (resource corpus) | optional-capability | [SRC-C N-49, D-29] |
| AVUI-MCP-002 | Every MCP tool MUST translate to a control-plane catalog operation; tool input schemas MUST derive from the command's typed argument declaration, and no tool MUST exist without a corresponding addressable control-plane object. | Protocol conformance test; Specification review | optional-capability | [SRC-C N-49, D-29] |
| AVUI-MCP-003 | MCP prompts MUST be reusable, parameterized operator workflows; expanding a prompt MUST produce content only, and executing any described action MUST pass the capability and consent path of §11.7. | Protocol conformance test (prompt expansion corpus) | optional-capability | [SRC-C N-49] |
| AVUI-MCP-004 | Tool results MUST use MCP structured content with an explicit output schema derived from the catalog result schema wherever applicable, and MUST always include a human-readable text fallback. | Protocol conformance test (structured-content round-trip) | optional-capability | [SRC-C N-49] |
| AVUI-MCP-005 | The adapter MUST implement MCP 2026-07-28 as its baseline over JSON-RPC 2.0 with stateless, self-contained requests carrying per-request protocol-version and capability metadata. | Protocol conformance test (2026-07-28 suite) | optional-capability | [SRC-C N-50]; [RAT §3] |
| AVUI-MCP-006 | The adapter MUST answer `server/discover` with server identity, supported protocol versions, and capability flags, and MUST provide author-exposure-filtered `tools/list`, `resources/list`, and `prompts/list` — listing exactly the surfaces the application author marked agent-exposable, independent of the session's current grants, while invocation and content access remain grant- and consent-checked per §11.7 — whose responses are deterministic for a fixed registry generation. | Protocol conformance test (discovery diff) | optional-capability | [SRC-C N-50]; [RAT §3] |
| AVUI-MCP-007 | The adapter MUST map the §11.3.2 error taxonomy onto MCP structured errors without loss of `code` or `retryable`, and MUST support MCP pagination, cancellation, and progress notifications correlated by trace ID. | Protocol conformance test | optional-capability | [SRC-C N-50] |
| AVUI-MCP-008 | Tools that are destructive, long-running, or data-egressing MUST declare the corresponding MCP annotations; annotations and descriptions MUST be treated as hints only and MUST NOT lower capability policy, bypass consent, or substitute for grants. | Protocol conformance test (annotation/authorization separation); Threat-model or risk analysis | optional-capability | [SRC-C N-50, D-32] |
| AVUI-MCP-009 | Compatibility with MCP 2025-11-25 MUST be optional and capability-declared, MUST be negotiated per request onto the same stateless handling, and MUST NOT resurrect the removed session handshake or `Mcp-Session-Id` behavior as baseline behavior. | Protocol conformance test (2025-11-25 compat profile); Specification review | optional-capability | [RAT §3]; [SRC-C N-50] |
| AVUI-MCP-010 | MCP client mode MUST import external servers as providers through the registry system of [file 06], surfacing external tools as typed commands, resources as provider-backed models, and prompts as workflow templates. | Profile conformance test; Protocol conformance test | optional-capability | [SRC-C N-51, D-29] |
| AVUI-MCP-011 | Imported external tools MUST appear in the command palette and tool-call inspector with provenance labels (server identity, transport, origin, negotiated version) and policy-assigned risk labels; server-supplied annotations MUST NOT set the risk label. | Acceptance scenario run (palette/inspector corpus) | optional-capability | [SRC-C N-51] |
| AVUI-MCP-012 | Each authenticated MCP client relationship MUST be represented as a §11.2.2 agent session; MCP's stateless request model MUST NOT require clients to perform a session handshake, and session correlation MUST be an adapter-internal concern. | Protocol conformance test (session correlation corpus) | optional-capability | [SRC-C N-50]; [RAT §3] |
| AVUI-MCP-013 | MCP server mode MUST default to stdio for local clients and use Streamable HTTP for remote clients; WebSocket MUST be used only where justified by the selected MCP profile and recorded in the capability profile. | Protocol conformance test (transport matrix); Specification review | optional-capability | [SRC-C N-55, D-31] |
| AVUI-MCP-014 | The MCP adapter MUST NOT introduce operations, capabilities, or error codes with no control-plane counterpart; any MCP-specific extension MUST be declared in the capability profile of Schema 11.3. | Specification review; Schema validation test | optional-capability | [SRC-C N-49, N-61, D-28] |
| AVUI-MCP-015 | AVUI/C++ and AVUI/Python MCP adapters MUST share the same tool/resource/prompt projection rules, discovery payloads, error mapping, and conformance suite; implementation-specific limits MUST be declared in the capability profile rather than silently diverging. | Conformance parity suite | optional-capability | [SRC-C N-61, D-34] |

### 11.5 AHP Adapter

#### 11.5.1 Embedded-host mode

In embedded-host mode the application embeds an AHP host that owns authoritative, immutable session state for agent interactions [SRC-C N-52, D-30]. The model has four commitments, following the official AHP semantics [RAT §3]:

1. **URI-addressed channels.** Session content is organized into channels addressed by URI (for example `ahp://session/{session}/channel/transcript`). Channels are the unit of subscription, authorization, and audit correlation; the adapter maps each channel onto control-plane objects — a transcript channel onto the session transcript of [file 09, §10.2.1], a status channel onto provider/diagnostic models — so channel content and widget state can never diverge silently.
2. **Snapshots plus ordered actions.** A joining client receives a snapshot of channel state at a declared sequence number, followed by an ordered stream of action envelopes with monotonically increasing host-assigned sequence numbers. Snapshot and stream together reconstruct state deterministically.
3. **Pure reducers.** Every state update flows through a pure reducer `state' = reduce(state, action)`: same state plus same action yields same next state, with no I/O, no wall-clock reads, and no hidden globals. Reducer purity is what makes multi-client synchronization, reconnect replay (§11.5.3), and headless record/replay (§11.8.2) decidable.
4. **Host authority.** The embedded host is the synchronization authority for its channels: it assigns sequence numbers, accepts or rejects actions, and resolves contention. The terminal-side single-writer invariant is unaffected — the host's reducers compute state, and the resulting view-model changes still reach the canvas only through the runtime queue (AVUI-CTL-012 cross-reference).

#### 11.5.2 Client mode

In client mode the application connects to an *external* AHP host, renders remote channels as views and widgets, and sends user actions to the host [SRC-C N-53]. Rendering is projection, not mirroring: channel state becomes provider-backed models through the same registry path as MCP client mode (§11.4.3), so layout, focus, keymaps, and accessibility treat hosted content exactly like local content.

User-initiated changes are **write-ahead optimistic actions**. The client applies the action's reducer locally at once (write-ahead), marks the resulting state provisional, and tags the action envelope with client-origin information — client ID, per-client action ordinal, and the base sequence number the action was computed against. The host then either accepts the action, assigning it an authoritative sequence number, or rejects it (for example as stale, §11.5.3). On acceptance, the client discards the provisional entry when the authoritative action stream reaches it (origin reconciliation by client ID plus ordinal); on rejection, the client rolls the provisional state back by replaying the authoritative stream over the last accepted snapshot. Provisional state is visually marked where its provisional nature matters to operator decisions (for example pending message sends), so optimism never masquerades as authority.

#### 11.5.3 Multi-client authority model (AHP 0.8.0)

AHP 0.8.0 deployments contain three distinct authority tiers, and the adapter keeps them explicit [SRC-C N-54]:

- **UI-local state** (scroll offsets, transient composer drafts, local selection) is owned by the terminal under the single-writer invariant; it is never synchronized and never enters channels.
- **Application-authoritative state** (widget models, providers, bindings) is owned by the AVUI runtime; in embedded-host mode the host projects it into channels, and the runtime remains the source of truth for everything the host does not own.
- **External-host-authoritative state** (channel content in client mode) is owned by the external host; the terminal renders it and proposes actions but never unilaterally commits to it.

The terminal remains single-writer locally even while the agent host is the synchronization authority for channel state: reducer outputs become frame inputs, never direct canvas writes.

Protocol robustness follows the AHP versioning rules [RAT §3]. At initialize time the peers perform **SemVer protocol negotiation**: each side declares its supported range; the session proceeds at the highest mutually supported version, and an empty intersection fails negotiation (`NEGOTIATING → DISCONNECTED`). Because AHP is pre-1.0, minor-version differences may change semantics, so the adapter additionally performs **channel stability checks**: the host's channel set and each channel's stability index are compared against the client's expectations, and a channel whose stability index has advanced incompatibly is marked degraded — rendered read-only with a diagnostic — rather than operated on stale assumptions. AHP 1.0.0 is tracked as an unreleased future gate; nothing here presumes its final semantics.

**Worked example: AHP reconnect with snapshot catch-up and stale-action rejection.** Client C is connected to an embedded host H over a local message port, subscribed to channel `ahp://session/s1/channel/transcript`. State at disconnect: C has applied authoritative actions through sequence 128; H's channel head is also 128. (1) The transport drops. C's session FSM stays `ACTIVE` per the adapter's reconnect grace policy while C buffers two user actions as write-ahead optimistic entries `C#9` (base 128) and `C#10` (base 128), rendering their effects as provisional. (2) While C is disconnected, a second client submits actions that H accepts as sequences 129–131. (3) C reconnects: SemVer negotiation agrees on 0.8.0; channel stability index matches; C presents its last accepted sequence 128. (4) H offers snapshot catch-up: snapshot S at sequence 131 (cheaper than replaying 129–131 and any interim snapshots, and mandatory when H has compacted its log). C replaces channel state with S131. (5) Reconciliation: C checks its pending queue against the snapshot — `C#9` and `C#10` are not present in the authoritative history, so C re-submits them with base 131. (6) H accepts `C#9` as sequence 132; C discards the provisional entry when the stream delivers 132 with origin `C#9`. H rejects `C#10` as **stale** — a conflicting accepted action at 131 invalidated its preconditions — returning the structured error `action.stale` of the §11.3.2 taxonomy with the current authoritative head sequence in its context and `retryable: true` (rebase onto the current head and resubmit). (7) C rolls back the provisional effect of `C#10` by re-reducing from S131 plus action 132, surfaces the rejection in the transcript as a system block with the trace ID, and records both the acceptance and the stale rejection in the audit log. Observable outcomes: exactly one visible send for `C#9`; a marked rejection for `C#10`; channel state identical on C and H at sequence 132; audit records correlated to the reconnect trace ID.

**Table 11.8 — Normative requirements: AHP adapter**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AHP-001 | In embedded-host mode the host MUST own authoritative, immutable session state; clients MUST NOT mutate channel state except by submitting actions to the host. | Protocol conformance test (host-authority corpus) | optional-capability | [SRC-C N-52, D-30] |
| AVUI-AHP-002 | Channel state MUST be delivered as URI-addressed channels comprising a snapshot at a declared sequence number followed by an ordered action stream with monotonic host-assigned sequence numbers. | Protocol conformance test (snapshot/stream reconstruction) | optional-capability | [SRC-C N-52]; [RAT §3] |
| AVUI-AHP-003 | All channel state updates MUST flow through pure reducers with no I/O, no wall-clock reads, and no hidden state; identical (state, action) inputs MUST produce identical next state. | Unit or property test (reducer determinism corpus) | optional-capability | [SRC-C N-52]; [RAT §3] |
| AVUI-AHP-004 | In client mode the adapter MUST render external channels as views/widgets through provider-backed models and MUST send user actions to the host; hosted content MUST follow the same layout, focus, keymap, and accessibility rules as local content. | Profile conformance test; Headless golden display-list test | optional-capability | [SRC-C N-53, D-30] |
| AVUI-AHP-005 | Client-mode write-ahead optimistic actions MUST carry client origin (client ID, per-client ordinal, base sequence number), MUST be reconciled against authoritative server sequence numbers, MUST be rolled back on rejection by replaying the authoritative stream, and MUST be visibly marked provisional where operator decisions depend on them. | Protocol conformance test (origin-reconciliation corpus) | optional-capability | [SRC-C N-53]; [RAT §3] |
| AVUI-AHP-006 | The adapter MUST distinguish and separately manage UI-local, application-authoritative, and external-host-authoritative state; state in one tier MUST NOT be silently committed to another. | Specification review; Unit or property test | optional-capability | [SRC-C N-54] |
| AVUI-AHP-007 | The terminal MUST remain single-writer locally while the AHP host is the synchronization authority for channel state; reducer outputs MUST reach the canvas only as frame inputs through the runtime queue. | Specification review; Unit or property test (queue mediation) | optional-capability | [SRC-C N-54]; C-03 |
| AVUI-AHP-008 | The adapter MUST perform initialize-time SemVer protocol negotiation, proceeding at the highest mutually supported version and failing negotiation when the supported-range intersection is empty. | Protocol conformance test (version matrix) | optional-capability | [SRC-C N-54]; [RAT §3] |
| AVUI-AHP-009 | The adapter MUST perform channel stability checks per AHP 0.8.0; a channel whose stability index has advanced incompatibly MUST be degraded to read-only with a diagnostic rather than operated on stale assumptions. | Protocol conformance test (stability-index corpus) | optional-capability | [SRC-C N-54]; [RAT §3] |
| AVUI-AHP-010 | On reconnect the adapter MUST support snapshot catch-up and ordered replay from the client's last accepted sequence, reconstructing channel state deterministically per the worked example of §11.5.3. | Protocol conformance test (reconnect corpus); Acceptance scenario run (worked example) | optional-capability | [SRC-C N-54]; [RAT §3] |
| AVUI-AHP-011 | The adapter MUST implement stale-action rejection: an action whose base sequence or preconditions are invalidated by accepted actions MUST be rejected with a structured error carrying the current head sequence, and the client MUST roll back its provisional effect. | Protocol conformance test (stale-rejection corpus) | optional-capability | [SRC-C N-54]; [RAT §3] |
| AVUI-AHP-012 | Because AHP is pre-1.0, the adapter MUST degrade gracefully across minor-version differences — disabling affected channels rather than failing the session — and MUST declare the negotiated version and any degradation in the capability profile. | Protocol conformance test (degradation matrix); Schema validation test | optional-capability | [RAT §3]; [SRC-C N-54] |
| AVUI-AHP-013 | AHP MUST use JSON-RPC over WebSocket for remote clients and local IPC/message-port transport for embedded/local clients, per the transport matrix of Table 11.9. | Protocol conformance test (transport matrix) | optional-capability | [SRC-C N-55, D-31] |
| AVUI-AHP-014 | Each AHP client or embedded-host peer relationship MUST be represented as a §11.2.2 agent session, including reconnect handling within the reconnect grace policy and full teardown cleanup on `DISCONNECTED`. | Protocol conformance test (session FSM corpus) | optional-capability | [SRC-C N-52, N-54] |
| AVUI-AHP-015 | AVUI/C++ and AVUI/Python AHP adapters MUST share channel semantics, reducer contracts, negotiation behavior, reconciliation rules, and conformance tests; implementation-specific limits MUST be declared in the capability profile rather than silently diverging. | Conformance parity suite | optional-capability | [SRC-C N-61, D-34] |

### 11.6 Transports

#### 11.6.1 Transport matrix

Transports are fixed per protocol and locality [SRC-C N-55, D-31]; adapters do not negotiate arbitrary transports.

**Table 11.9 — Transport matrix**

| Adapter / mode | Locality | Transport | Authentication | Authorization | TLS | Origin display | Disconnect cleanup |
|---|---|---|---|---|---|---|---|
| MCP server | local (default) | stdio (spawned child process) | Implicit: same-user child process; parent verifies the spawned binary path | Grants from §11.7.1 issued at negotiation | n/a (no socket) | Client identity shown in introspection UI | stdio close → `DISCONNECTED` teardown per Table 11.2 |
| MCP server | remote | Streamable HTTP; WebSocket only if justified by the selected MCP profile (AVUI-MCP-013) | Required: token or client-credential flow per [file 14] | Grants at negotiation, re-checked per request | Required | Origin (address, credential identity) displayed and logged | Stream close or timeout → `DISCONNECTED` teardown |
| MCP client | remote | Streamable HTTP to the external server | Per external server's scheme; secrets held in the secret store, never in config literals | n/a (AVUI is the client) | Required | Server origin displayed in palette/inspector provenance labels | Connection loss surfaces as provider failure ([file 06]) |
| AHP embedded host | local | IPC / message port | Same-user peer credential check | Channel-scoped grants at initialize | n/a | Peer identity displayed | Port close → reconnect grace, then `DISCONNECTED` |
| AHP client / host | remote | JSON-RPC over WebSocket | Required: token or client-credential flow per [file 14] | Channel-scoped grants at initialize, re-checked per action | Required (wss) | Host/client origin displayed and logged | Socket close → reconnect path of §11.5.3, then `DISCONNECTED` |

The security floor is uniform for every remote row: authentication before `NEGOTIATING`, per-grant authorization thereafter, TLS wherever the transport crosses a process boundary over a network, origin display so the operator can always answer "who is connected," and disconnect cleanup that converges on the state-attached obligations of Table 11.2 (AVUI-CTL-020). Local stdio and IPC rows rely on same-user process boundaries and deliberately avoid opening sockets, so a default local deployment exposes no network attack surface at all. WebSocket for remote MCP is the documented exception, not a parallel default: its use must be justified by the selected MCP profile and recorded in the capability profile so reviewers can find every non-baseline listener.

**Table 11.10 — Normative requirements: transports**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-019 | Adapter transports MUST conform to Table 11.9: local MCP over stdio by default, remote MCP over Streamable HTTP with WebSocket only where justified by the selected MCP profile, AHP over JSON-RPC/WebSocket remotely, and AHP over local IPC/message-port locally. | Protocol conformance test (transport matrix); Specification review | optional-capability | [SRC-C N-55, D-31] |
| AVUI-CTL-020 | Every remote transport MUST require authentication before negotiation, per-grant authorization thereafter, TLS where applicable, operator-visible origin display, and disconnect cleanup per Table 11.2; default local deployments MUST NOT open network listeners. | Threat-model or risk analysis; Protocol conformance test (auth/TLS matrix) | optional-capability | [SRC-C N-55, D-31] |

### 11.7 Capability, Consent, and Audit

#### 11.7.1 Capability grant matrix

External agents receive scoped capabilities, never process-wide control [SRC-C N-56, D-32]. Table 11.11 defines the fourteen 1.0 grants. Each grant is separately scoped (to target address patterns where shown), separately revocable, and independently auditable. The default posture is deny-by-default with an inspect-only baseline: a freshly negotiated session with no explicit grants can perform `inspect` and `list` (grant-filtered) and nothing else — matching the cross-cutting posture of AVUI-CTL-002.

**Table 11.11 — Capability grant matrix**

| Grant ID | Authority conferred | Scope qualifier | Default | Typical catalog operations | Consent escalation |
|---|---|---|---|---|---|
| `tree.read` | Read the semantic/accessibility tree | per view | denied (baseline `inspect`/`list` excepted) | `get`/`watch` on semantree | none beyond grant |
| `state.read` | Read widget/provider/model/binding state | per class or address pattern | denied | `get`, `watch` | none beyond grant |
| `command.invoke` | Invoke commands declared safe (non-destructive) | per command name | denied | `command.invoke` (safe-declared) | approval overlay when policy marks target sensitive |
| `property.write` | Set validated properties; focus, selection, scroll | per view/widget pattern | denied | `property.set`, `focus.set`, `selection.apply`, `scroll.to`, `binding.update` | overlay for sensitive targets |
| `input.inject` | Inject normalized input events | per view | denied | `input.inject` | overlay per injection policy |
| `provider.exec` | Refresh providers; execute provider commands | per provider | denied | `provider.refresh`, `command.invoke` (provider commands) | overlay; argv shown exactly |
| `fs.read` | Read files through controlled file operations | path allowlist | denied | via provider/command surfaces | overlay on first access per path scope |
| `fs.write` | Write files through controlled file operations | path allowlist | denied | via provider/command surfaces | overlay with diff/preview |
| `net.access` | Network access through controlled operations | origin allowlist | denied | via provider/command surfaces | overlay; data-leaving indicator |
| `secret.reveal` | Reveal/use secrets from the secret store | per secret name | denied | via provider/command surfaces | overlay; redaction remains in audit |
| `data.export` | Export models, semantic trees, selections off-application | per model | denied | `model.export`, `snapshot.capture` | overlay with egress summary |
| `lifecycle.control` | Stop applications/Views; pause, resume, quarantine, or disconnect control sessions; snapshot restore | per object class or exact address | denied | `lifecycle.control`, `snapshot.restore` | overlay always on first use per session |
| `approval.manage` | Decide approval requests within delegated scope | per capability class | denied | `approval.decide` | overlay; never self-delegating |
| `config.reload` | Apply a validated configuration delta to the running application | per application address | denied | `config.reload` | overlay always on first use per session (redacted delta summary); deliberately not folded into `lifecycle.control` |

Grant checks happen at envelope dispatch, after argument validation and before queue submission; the check result (`granted`, `denied`, `consent-required`) is itself an auditable event (§11.7.3). Scoping is by address pattern over the grammar of [file 02, Schema 3.1], so a grant such as `property.write` on `avui://app/notes/view/main/widget/*` never widens to other views or applications.

**Vocabulary note.** The grant IDs `fs.read`, `fs.write`, `net.access`, and `secret.reveal` are this chapter's control-plane spellings of the unified capability vocabulary that file 14 will own normatively across the trust-profile permission matrix — the `filesystem.*`, `network.*`, `secrets.*`, and `process.*` families (forward reference). The mapping is one-to-one: `fs.read`/`fs.write` ↔ `filesystem.read`/`filesystem.write`, `net.access` ↔ `network.access`, `secret.reveal` ↔ `secrets.reveal`, and process-spawning authority ↔ `process.*`, surfaced through `provider.exec` and provider-backed `command.invoke`. Table 11.11 remains the canonical 1.0 grant-ID set for the control plane; file 14's matrix references these IDs under the unified names rather than redefining them, so the two vocabularies cannot fork.

**Internal-consumer grant posture.** The `config.reload` operation of Table 11.5 is also served, over the same envelope, to one designated internal consumer: the `avui reload` CLI of [file 07, §8.6.1] connects over the explicitly declared local control endpoint of [file 13, §14.1.2] and authenticates as the reserved session `internal` with `adapter: "internal"` (§11.7.3). It passes the same capability checks as any other consumer, differing only in transport and trust stance: a same-user, locally-verified peer holding an endpoint the instance chose to expose is granted `config.reload` on the application scope, is exempt from overlay presentation by that transport trust stance, and remains fully audited. Every external agent session needs the explicit `config.reload` grant plus the S3 consent routing above. This is not a second, privileged interface (AVUI-CTL-011): the endpoint speaks the shared framed envelope of [file 03, Schema 4.1] carrying ordinary `avui.control/v1` envelopes.

#### 11.7.2 Human consent routing

Dangerous external operations route through the same approval overlay as local actions [SRC-C N-57, D-33] — the `agent-approval` overlay and lifecycle of [file 09, §10.3.1]; this chapter owns only the routing decision and the protocol-visible fields [RAT §4]. When a capability check returns `consent-required`, the control plane creates an approval request object (`avui://app/{app}/approval/{approval}`) carrying the external origin: agent identity (client name, negotiated version, transport origin from Table 11.9), the operation and its catalog side-effect level, the target address, the arguments with sensitive values redacted, a diff or preview for mutating operations (file writes render through the diff viewer of [file 09, §10.3.3]; command executions render the exact argv), an explicit data-leaving-the-machine indicator for S3 egress operations, and a plain-language statement of consequences. The requesting envelope parks until the approval lifecycle reaches `DECIDED`, `TIMED_OUT` (default deny), or `WITHDRAWN`; the agent receives `consent.required` immediately and the final outcome as the envelope result or as `consent.denied`.

Consent scopes follow N-57: **once** (this envelope only), **session** (until this agent session disconnects), **scoped** (matching a declared address/capability pattern), and **remembered** (persisted per the grant persistence of [file 09, §10.4.2], subject to the policy ceilings of [file 14]). Two anti-escalation invariants are absolute. First, restricted or inspect-only trust stances cannot be silently escalated: when the document's stance of [file 07, §8.4.2] is `restricted` or `inspect-only`, consent prompts for grants the stance forbids are auto-denied with a recorded reason rather than presented, because presenting them would invite consent fatigue against a policy the operator already set. Second, no agent-supplied metadata — MCP annotations, tool descriptions, AHP action metadata — ever lowers the policy, per AVUI-MCP-008.

**Worked example: MCP tool invocation routed through the approval overlay.** Application `notes` runs an MCP server on stdio with grants `state.read`, `tree.read`, and `command.invoke` for the safe-declared command `search.entries` only. (1) Client `orchestrator-cli 0.4` completes negotiation (`NEGOTIATING → ACTIVE`); discovery lists tools `search.entries` and `entry.append` — the latter visible because the author marked it agent-exposable, though the session lacks its grant. (2) The client calls tool `entry.append` with arguments `{ "text": "…", "target": "avui://app/notes/model/entries" }`. The adapter translates the call into a `command.invoke` envelope (S3, required grant `provider.exec` for this command). (3) Dispatch-time capability check: grant absent → `consent-required`. The adapter returns the MCP structured error `consent.required` with the trace ID and parks the envelope. (4) The approval overlay presents: agent identity `orchestrator-cli 0.4 (stdio, same-user)`, operation `command.invoke: entry.append`, target address, arguments with the text preview, risk label `high` from policy, and consequences ("appends to the entries model and persists on next snapshot"). (5) The operator chooses **allow once**. The approval record `avui://app/notes/approval/apr-1042` becomes `DECIDED` with scope `once`. (6) The command executes through the runtime queue; the tool result returns MCP structured content (`CommandResult`) plus a human-readable summary line. (7) Audit records close the loop: the capability check, the approval decision, and the command invocation share one trace ID and correlate to the tool-call block in the transcript. A second call to `entry.append` in the same session repeats from step 3, because the scope was `once` — demonstrating that consent scope, not politeness, bounds repetition.

#### 11.7.3 Audit record schema

Every external-agent request, capability decision, approval, command invocation, data export, input injection, snapshot restore, and lifecycle action enters a bounded, structured audit log [SRC-C N-58]. This chapter owns the record schema and event meanings; storage, retention bounds, and rotation are owned by [file 13], and the redaction policy is owned by [file 14] [RAT §4].

**Schema 11.2 — Protocol audit record (`avui.audit/v1`)**

```json
{
  "recordId": "aud_6f21…",
  "timestamp": "2026-09-01T10:14:03.512Z",
  "sequence": 10231,
  "sessionId": "ses_3c19…",
  "adapter": "mcp",
  "clientIdentity": { "name": "orchestrator-cli", "version": "0.4", "transport": "stdio", "origin": "same-user" },
  "traceId": "trc_77aa01…",
  "correlation": { "transcriptBlockId": "blk_811", "toolCallId": "tc_44" },
  "event": "capability.check",
  "operation": "command.invoke",
  "target": "avui://app/notes/model/entries",
  "capabilityCheck": { "grant": "provider.exec", "result": "consent-required" },
  "approvalRef": null,
  "outcome": { "status": "pending", "errorCode": null },
  "redaction": { "applied": true, "fields": ["arguments.text"], "policy": "default-redact" },
  "payloadDigest": "sha256:9c1e…"
}
```

Required fields and constraints: `recordId`, `timestamp` (RFC 3339, wall clock for display), and `sequence` (per-session monotonic, for ordering) are always present. `sessionId`/`adapter`/`clientIdentity` identify the origin; internal-consumer records use the reserved session `internal`. `event` is drawn from the closed set `session.*` (Table 11.3), `capability.check`, `approval.*` (mirroring [file 09, Table 10.6]), `operation.invoke`, `operation.result`, `data.export`, `input.inject`, `snapshot.capture`, `snapshot.restore`, `lifecycle.control`, `config.reload`, and `replay.marker`. `traceId` is mandatory and correlates the full chain — envelope, approval, execution, transcript/tool-call record — so one query reconstructs an incident end to end. Secrets and sensitive values are redacted by default *before* the record is written: `redaction.applied` is true whenever any field was redacted, `redaction.fields` names the redacted paths, and `payloadDigest` commits to the pre-redaction payload without storing it, enabling integrity verification during replay review (§11.8.2) without retaining the secret. The audit log is bounded; when retention evicts records, the eviction itself is recorded so gaps are never silent.

**Table 11.12 — Normative requirements: capability, consent, and audit**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-021 | The control plane MUST implement the fourteen scoped grants of Table 11.11 as separate, independently revocable grants with deny-by-default posture and an inspect-only baseline limited to grant-filtered `inspect` and `list`. | Protocol conformance test (grant matrix corpus) | optional-capability | [SRC-C N-56, D-32] |
| AVUI-CTL-022 | Operations requiring consent MUST route through the approval overlay of [file 09, §10.3.1] presenting agent identity, operation, target, redacted arguments, diff/preview, data-leaving indicator, and consequences; consent scopes MUST be exactly once/session/scoped/remembered per policy, and restricted or inspect-only stances MUST auto-deny forbidden grants rather than presenting prompts. | Acceptance scenario run (worked example of §11.7.2); Protocol conformance test | optional-capability | [SRC-C N-57, D-33] |
| AVUI-CTL-023 | Every external-agent request, capability decision, approval, command invocation, data export, input injection, snapshot restore, and lifecycle action MUST produce a Schema 11.2 audit record with mandatory trace ID and correlation fields; secrets and sensitive values MUST be redacted before the record is written, with `payloadDigest` committing to the pre-redaction payload. | Schema validation test; Acceptance scenario run (trace-correlation scenario) | optional-capability | [SRC-C N-58, D-33] |

### 11.8 Introspection, Recording, and Parity

#### 11.8.1 Agent-control introspection UI

A built-in diagnostic view — the agent-control inspector — gives the operator live authority over the control surface [SRC-C N-59]. It shows, per connected MCP/AHP client: client identity and transport origin, negotiated protocol versions, the session FSM state of Table 11.2, granted capabilities with their scope qualifiers, active `watch` subscriptions, pending approvals with age, request rates (per-operation counts over a sliding window), failure counts by error code, and the most recent audited actions (a tail of Schema 11.2 records, redacted as stored). From the same view the operator can **pause** a session (`ACTIVE → PAUSED`), **resume** it, **revoke** individual grants (taking effect at the next envelope dispatch), **disconnect** a session, or **quarantine** it — each action itself an audited, operator-originated control operation. The inspector is composed from ordinary widgets per the profile rules of [file 09]; its storage plumbing and retention are owned by [file 13]; and it remains reachable in headless mode through the CLI `inspect` surface of [file 07, §8.6.1], because an operator locked out of oversight by a rendering failure would be a security defect, not a usability one.

#### 11.8.2 Protocol/session record and replay

External-agent protocol traffic can be recorded and replayed headlessly for regression tests, security review, and bug reports [SRC-C N-60]. Recording captures, per session, the ordered envelope stream (requests and results), AHP snapshots and ordered actions where applicable, approval requests and decisions, and reconciliation outcomes (accepted, rebased, stale-rejected), all through the same redaction pipeline as Schema 11.2 — recorded traffic contains no recoverable secrets, and `payloadDigest` values let a reviewer verify that replay consumed the same logical inputs. Replay reconstructs the session against a headless runtime ([file 03, §4.1]) with three guarantees: ordering is preserved exactly (sequence numbers and inter-envelope dependencies are replayed, not re-timed); approvals resolve from the recording rather than prompting; and destructive side effects are not re-executed by default — `command.invoke` for provider-exposed commands, `input.inject`, `fs.write`-backed operations, `snapshot.restore`, `lifecycle.control`, and `config.reload` replay as verified stubs whose recorded results are asserted against the catalog result schemas (`config.reload` results are asserted against `ConfigReloadResult` and never re-applied to the replayed configuration, so a replay never mutates the replayed configuration), with live re-execution available only behind an explicit opt-in flag recorded in the replay metadata. File 13 owns the recording file format, retention, and the `record`/`replay` CLI mechanics; this chapter owns what is captured per protocol and the semantic equivalence a replay must demonstrate.

#### 11.8.3 Cross-language parity

AVUI/C++ and AVUI/Python share one control model [SRC-C N-61, D-34]: the same addressable object classes, the same operation names and catalog metadata (Table 11.5), the same capability IDs (Table 11.11), the same error taxonomy (§11.3.2), the same JSON Schemas (Schemas 11.1–11.3), and one shared conformance suite — the protocol conformance tests and the parity suite of [file 15] run against both implementations and diff their discovery payloads, result schemas, and audit records. Divergence is permitted only where an implementation genuinely cannot match the other (for example platform transport availability), and then only as a declared entry in the machine-readable capability profile — never as silent behavior difference (AVUI-MCP-015, AVUI-AHP-015).

**Schema 11.3 — Implementation capability profile (`avui.capability/v1`)**

```json
{
  "profile": "avui.capability/v1",
  "implementation": { "name": "AVUI/Python", "version": "1.0.0", "runtime": "3.11+" },
  "controlPlane": { "envelopeVersions": ["avui.control/v1"], "operations": ["inspect", "…"], "maxEnvelopeBytes": 262144 },
  "protocols": {
    "mcp": { "present": true, "baseline": "2026-07-28", "compat": ["2025-11-25"], "transports": ["stdio", "streamable-http"], "extensions": [] },
    "ahp": { "present": true, "versions": ["0.8.0"], "transports": ["websocket", "message-port"] }
  },
  "grants": ["tree.read", "state.read", "…"],
  "limits": { "maxSessions": 8, "maxSubscriptionsPerSession": 64, "timeoutBoundsMs": { "min": 500, "max": 300000 } },
  "deviations": [{ "id": "PY-001", "statement": "AVUI-AHP-013: message-port transport unavailable on Windows; IPC socket used", "reason": "platform" }]
}
```

Field contract: `implementation` identifies which realization produced the profile. `controlPlane.operations` lists every Table 11.5 operation the build serves, as required by the catalog-closure rule of AVUI-CTL-017; a build compiled without an adapter still publishes the control-plane section when `avui-host` is available. `protocols.mcp.compat` declares any 2025-11-25 compatibility per AVUI-MCP-009; `protocols.*.present` reflects the build gate of §11.1.1. `grants` lists the grants the build can enforce. `limits` records implementation resource limits so test harnesses can negotiate instead of probe. `deviations` is the machine-readable record for recommended-level deviations per [file 00, §1.1.1] and for the parity obligations of AVUI-MCP-015 and AVUI-AHP-015; each entry names the affected requirement ID, the deviation, and the reason. Profiles are emitted by the `doctor`/`inspect` tooling of [file 07, §8.6.1] in `--format json` and are diffed in CI across the two implementations.

**Table 11.13 — Normative requirements: introspection, recording, and parity**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-024 | The implementation MUST provide an agent-control introspection UI showing per-client identity, negotiated versions, session state, granted capabilities with scopes, active subscriptions, pending approvals, request rates, failures, and recent audited actions; the operator MUST be able to pause, resume, revoke grants, disconnect, or quarantine a session from it, and equivalent oversight MUST be reachable in headless mode. | Acceptance scenario run (inspector scenario); Profile conformance test | optional-capability | [SRC-C N-59, D-33] |
| AVUI-CTL-025 | Protocol/session recording MUST capture ordered envelopes, AHP snapshots and actions, approvals, and reconciliation outcomes through the §11.7.3 redaction pipeline; headless replay MUST preserve ordering, resolve approvals from the recording, and MUST NOT re-execute destructive side effects except behind an explicit recorded opt-in. | Acceptance scenario run (replay equivalence); Soak, fuzz, or failure-injection run | optional-capability | [SRC-C N-60, D-33] |

### 11.9 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Initial draft of chapter 11 per outline §11 and ratifications: opt-in gating and no-ambient-authority non-goals (§11.1); protocol-neutral control plane with MCP/AHP concept mapping (Table 11.1) and shared agent session lifecycle FSM with state-attached cleanup (Tables 11.2–11.3); versioned operation envelope (Schema 11.1) and closed operation catalog with side-effect taxonomy (Table 11.5); MCP adapter (server surfaces, 2026-07-28 stateless discovery with optional declared 2025-11-25 compatibility, client-mode import with provenance/risk labels); AHP adapter (embedded host with pure reducers, client-mode write-ahead reconciliation, AHP 0.8.0 authority model with SemVer negotiation, stability checks, and the reconnect worked example); transport matrix (Table 11.9); capability grant matrix (Table 11.11), consent routing with the MCP approval worked example, and audit record schema (Schema 11.2); introspection UI, redacted record/replay, and cross-language capability profile (Schema 11.3). | AVUI-CTL-008…025, AVUI-MCP-001…015, AVUI-AHP-001…015 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (27 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-CTL-008, AVUI-CTL-009, AVUI-CTL-010, AVUI-CTL-011, AVUI-CTL-012, AVUI-CTL-014, AVUI-CTL-015, AVUI-CTL-016, AVUI-CTL-017, AVUI-CTL-018, AVUI-MCP-002, AVUI-MCP-008, AVUI-MCP-009, AVUI-MCP-010, AVUI-MCP-013, AVUI-MCP-014, AVUI-AHP-004, AVUI-AHP-006, AVUI-AHP-007, AVUI-AHP-010, AVUI-AHP-012, AVUI-CTL-019, AVUI-CTL-020, AVUI-CTL-022, AVUI-CTL-023, AVUI-CTL-024, AVUI-CTL-025 | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass (editorial, file 16 review finding): `action.stale` adopted into the §11.3.2 operation/control error taxonomy as the AHP-adapter-issued structured stale-action rejection carrying the current authoritative head sequence, retryable after rebase and resubmission; the §11.5.3 reconnect worked example now names the code. This aligns the owning chapter with the error catalog and AHP message example republished in [file 16, §17.4.1]. No new canonical ID allocated and no requirement row changed — AVUI-AHP-011 already mandates the structured stale rejection with the current head sequence. | AVUI-AHP-011 (prose context only; row unchanged) | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
