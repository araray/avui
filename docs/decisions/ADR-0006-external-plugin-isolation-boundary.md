# ADR-0006: External plugin isolation boundary — qualification criteria and deferred implementation posture

- **Status:** proposed (owner-ratified 2026-09-29 (owner decision sheet P4: all ok); previously coordinator proxy acceptance pending; owner ratification review
  outstanding — per [file 00, §1.2.3] this record settles the contract so normative
  chapters, the capability profile, and implementations can agree without implementing a
  protocol nobody has committed to build).
- **Date:** 2026-09-06
- **Supersedes / reopens:** none — it operationalizes the deliberately deferred clause of
  AVUI-PLG-014 ([file 13, §14.3.4]: "registry entry metadata MUST be sufficient to route
  factories through an out-of-process boundary; specification of an external plugin
  protocol itself is deferred") rather than reopening a ratified decision.

## Context and new evidence

The plugin trust model of [file 13, §14.3.4] is deliberately plain: in-process plugins are
*trusted code* executing with the full authority of the application, exactly like
application code ([retained item 135]; [SRC-A §29.1]); the controls are front-loaded —
discovery allowlists (AVUI-PLG-008), hardened mode (AVUI-PLG-009), declared capabilities
checked against the trust stance (AVUI-PLG-004), and version-range gating
(AVUI-PLG-012) — rather than runtime confinement. AVUI-PLG-014 freezes the design
constraint that registry metadata must be *sufficient to route* a factory through an
out-of-process boundary and defers the protocol specification itself, with `deferred`
release applicability.

Three facts make a precise decision (not a protocol) necessary now:

1. **The metadata half of AVUI-PLG-014 is now frozen and conformant.** The shared
   registry-entry schema (`schemas/avui.registry-entry.v1.schema.json`, produced by swarm
   task B03-P0) gives every entry of all nine kinds a closed `trustIsolation` member whose
   reserved value `out-of-process-isolated` classifies the execution posture, plus
   `capabilities`, `origin`, and `framework` — exactly the routing inputs §14.3.4 said
   would make a future boundary need "no registry schema change". The remaining freedom
   is the boundary mechanics, and left undecided it invites either silent
   over-promising ("this classification means we sandbox it" — it must not, [file 14,
   §15.2.2]) or ad-hoc per-realization plumbing.
2. **The transport half already exists normatively.** [File 03, §4.2.6] specifies the
   shared framed envelope (Schema 4.1), the `HELLO`/`WELCOME` handshake and its peer roles
   (Table 4.3), bounded payloads and queues (AVUI-RUN-022), malformed-frame handling
   (AVUI-RUN-023), serialization safety (AVUI-RUN-019), and supervised worker lifecycle
   ([file 03, §4.2.5], AVUI-RUN-017). The out-of-process `avui-host` mode and optional
   provider/view worker processes already ride this machinery (AVUI-RUN-018/024). Any
   external-plugin boundary that grew its own wire protocol would violate AVUI-RUN-018
   and AVUI-CTL-011's no-second-interface principle by analogy.
3. **No implementation pressure exists in either realization.** Neither AVUI/C++ nor
   AVUI/Python ships an out-of-process plugin loader; the crash- and blocking-prone cases
   the boundary would serve (command providers, CPU-heavy parsing, view workers) already
   have optional process paths ([file 03, §4.2], AVUI-RUN-015/016/017). Specifying a
   binding protocol now would freeze wire details with zero field experience — the same
   failure mode AVUI-PLG-014's `deferred` classification was chosen to avoid
   ([retained item 135]; D-08).

The capability-truth invariant (every advertised capability is real, every absence is
advertised) requires that whatever is not built be *precisely* advertised as absent, not
left ambiguous — an unspecified boundary cannot be one that documents accidentally claim.

## Decision

### D1. Release posture: truthfully advertised optional absence; implementation deferred

The external plugin isolation boundary **is not implemented in the current release and
MUST NOT be advertised as present**. It remains a designed, reserved, optional capability:

- Registry entries may carry `trustIsolation: "out-of-process-isolated"` (frozen by the
  shared schema). A conformant 1.0 build MUST treat loading such an entry as a
  registration error — the classification is a *qualification claim*, and refusing it is
  the honest 1.0 behavior — while `doctor` and the inspector MUST still list the entry
  with its origin and its classification, so operators can see what was refused and why.
- A build advertises the absence through its implementation capability profile
  (`avui.capability/v1`): the boundary is an absent optional capability, recorded in the
  profile's `deviations` list with a stable deviation code (`external-plugin-boundary` +
  status `absent-deferred`), exactly as compiled-out MCP/AHP adapters are advertised
  (optional-capability rows of [file 10]). Documentation MUST state the same posture
  AVUI-PLG-013 states for in-process trust: no registry, allowlist, or classification is
  a sandbox.
- **Escalation condition:** the boundary becomes a *specified, required-to-implement*
  work item only when the owner accepts this ADR's implementation clause explicitly or a
  release gate demands it (for example a security finding that trusted in-process
  third-party plugins are an unacceptable deployment posture for a target user). Until
  then, D2–D10 below are the *design contract* the future implementation must satisfy —
  normative for direction, non-normative as a wire spec, so no dead schema is published.

This resolves the I03 step-5 recommendation: PLG-014 is recorded as a precise deferred
optional boundary, with the advertisement mechanics fixed, rather than silently dangling
or implemented under pressure.

### D2. In-process vs out-of-process qualification criteria

Registration-time classification chooses the execution posture. An entry MAY be qualified
`out-of-process-isolated` only when at least one of these holds:

| # | Criterion | Rationale |
|---|---|---|
| Q1 | Trust cannot be established for the origin: signature verification (composed outside core per [file 13, §14.3.4]) is unavailable, fails, or the publisher is not in the deployment's trust list | Trust elevation must be explicit ([file 14, §15.2.2], D-20) |
| Q2 | Crash-domain separation is required: the entry's failure mode includes native faults (C/C++/Rust extensions, FFI) that a process boundary can contain but an in-process handler cannot | AVUI-RUN-017 containment semantics; terminal integrity of [file 03, §4.1] must survive |
| Q3 | The entry needs resource ceilings an in-process entry cannot be given: independent address space, enforced CPU/memory caps, or watchdog kill | Bounded-everything invariant; [file 14, §15.2.1] limits are per-mechanism |
| Q4 | The entry performs long-blocking or host-interaction work whose liveness must not couple to the UI writer | AVUI-RUN-010 (no blocking on the writer); provider worker precedent |
| Q5 | The deployment's policy declares third-party code untrusted regardless of origin (hardened deployment posture) | AVUI-PLG-009 hardened mode composes with isolation |

Classification defaults: **widgets, transforms, and themes MUST be in-process** in 1.0 —
widgets participate in the frame-rate and layout contracts ([file 04]) that a process
boundary cannot honor without the full view-worker machinery (AVUI-RUN-021) and the
display-list is the only safe export; transforms and themes are latency-critical,
pure-computation surfaces where the boundary costs more than it contains. Providers,
commands, serializers, config extensions, and dev tools MAY be qualified out-of-process
under Q1–Q5. Process isolation is always capability- and policy-driven, never mandatory
(AVUI-RUN-015/016): a deployment that grants trust keeps the in-process default.

The classification is metadata for routing and documentation, never a guarantee: an
out-of-process plugin process still executes with the host user's full privileges —
isolation contains *faults*, not *authority* ([file 14, §15.2.2]: AVUI is a UI framework,
not a sandbox).

### D3. Metadata and capability negotiation (no schema change)

Routing consumes exactly the frozen registry-entry members; the entry schema gains no new
member (AVUI-PLG-014's "no registry schema change" property is preserved by construction):

- `trustIsolation` selects the posture; `capabilities` are the entry's required grants,
  checked by the capability policy engine ([file 14, §15.2.3]) against the active trust
  stance *both* at registration and again at the boundary before any factory work runs —
  the same two-check discipline as `config.reload` ([file 10, §11.3.2]).
- `origin` feeds the discovery allowlist (AVUI-PLG-008), the supply-chain surface
  (`doctor`, SBOM; AVUI-PLG-015), and the audit record for every boundary decision.
- `framework` is checked by `on_compat_check` before the process is spawned
  (AVUI-PLG-012).
- Negotiation rides the existing `HELLO`/`WELCOME` handshake ([file 03, Table 4.3]): a
  boundary connection declares a new peer role `plugin-worker` (additive to the closed
  role set: `view-worker`, `provider-worker`, `host-client` — additive enum evolution of
  the payload family, no envelope major bump, AVUI-CTL-016's additive rule applied to the
  envelope), carrying its identity, PID, protocol `major.minor`, and its declared
  capability list; `WELCOME` answers with the accepted protocol version, codec, run
  identifier, and the configuration subset the entry's schema admits. Major-version
  mismatch refuses the connection; minor downgrade degrades (AVUI-RUN-020).

### D4. Reuse the framed envelope — no new protocol

All boundary traffic uses Schema 4.1 verbatim (AVUI-RUN-018): 4-byte big-endian length, 1
flag byte, 1 type byte, bounded versioned payload; anonymous pipe pairs, socketpairs, or
stdio as transports; schema-constrained MessagePack/CBOR/JSON payloads only — pickle,
native object graphs, and code-carrying formats are forbidden on this path exactly as on
every IPC path (AVUI-RUN-019). The boundary defines one new payload-family schema id,
`avui.plugin/v1` (registration handoff, factory invocation, result streaming), reserved
here but *not specified* in this ADR (D1). `HOST_OP`, `VM_*`, `CONTROL`, and `ERROR`
frames are reused unchanged where applicable; MCP and AHP remain external formats that
are never tunneled through or replaced by this envelope (AVUI-RUN-024).

### D5. Process ownership and local endpoint authentication

- The owning Application's process supervisor spawns the plugin process with
  spawn-equivalent semantics, supervised with heartbeat liveness, parent-death detection,
  and bounded exponential restart backoff ([file 03, §4.2.5]; AVUI-RUN-017). Plugin
  processes are children of the application process; ownership never outlives the
  Application (AVUI-PLG-011's application-scoped rule extended to process lifetime).
- Endpoint authentication is by construction, not by credential: the only permitted
  transports are the pipe pair/socketpair created at spawn and inherited by the child, or
  stdio of the spawned process. No filesystem-listening socket, no named pipe in a shared
  namespace, no port — the endpoint is unguessable and unreachable by third parties
  because it is never published. Where a socketpair crosses a same-user boundary anyway,
  peer-credential verification (SO_PEERCRED / pipe SID) is required before the first
  envelope is read, matching the `config.reload` endpoint discipline ([file 10, §11.3.2]
  as amended by ADR-0002 D6.3). This inherits AVUI-CTL-020's local-posture rule a
  fortiori: a plugin boundary never opens a network listener.
- Discovery allowlists and hardened mode still gate *whether* the process is spawned at
  all (AVUI-PLG-008/009): the boundary adds fault containment, not a discovery path.

### D6. Rate and size limits

All Schema 4.1 limits apply unchanged (AVUI-RUN-022): frame ceiling `ipc.max_frame`
(default 32 MiB), per-direction bounded queues (default 256 messages) with documented
coalescing, compression only when negotiated above `ipc.compress_threshold` (16 KiB).
Boundary-specific ceilings are declared per deployment in the capability profile's
`limits` (`avui.capability/v1`), at least: maximum concurrently running plugin processes
per Application, per-plugin frame rate on result streams (with drop-and-count
backpressure, never silent loss), and a registration metadata ceiling — a plugin's
registry-entry documents are already individually bounded by the shared schema (name
≤ 512 bytes, summary ≤ 256 scalars, capabilities ≤ 32, origin ≤ 2 KiB URI). Oversized or
over-rate traffic is handled by the ordinary malformed/backpressure paths (counted,
answered, never applied; AVUI-RUN-023), and repeated violations escalate per D7.

### D7. Crash, restart, and quarantine

- A plugin process crash is contained: the affected entry transitions to a disabled
  state with the last-known-good contribution retained or rolled back as its kind
  requires, a diagnostic names the entry, its origin, and the exit status, and the
  application continues (the same hook-failure semantics as Table 14.12's `on_app_start`:
  disable the plugin, continue, unless declared required). Restart attempts follow
  bounded exponential backoff ([file 03, §4.2.5]); a restart budget exhausted within one
  application run disables the entry for that run.
- **Plugin quarantine** (application-scoped, mirroring the agent-session quarantine of
  [file 10, Table 11.2]): repeated protocol violations — malformed-frame floods, repeated
  capability denials, heartbeat loss, redaction-bypass attempts — quarantine the entry:
  all in-flight work is cancelled, the process is torn down under supervision, the entry
  is disabled for the remainder of the run, and an audit record with evidence reference
  is written through the audit pipeline ([file 13, §14.4.4]). Quarantine is never
  process-global: coexisting Applications quarantine independently (AVUI-RUN-005,
  AVUI-PLG-011).
- Terminal integrity is inviolate across all failure paths: quarantine, crash, and
  restart never touch the terminal; registration and validation failures still complete
  before raw/alternate-screen entry (AVUI-PLG-007).

### D8. Terminal-handle prohibition

A plugin process MUST NOT receive any terminal-capable handle: it is spawned with no
inherited stdio/ctty (its stdio are the framed envelope's pipes plus a diagnostics pipe),
and it MUST NOT receive the terminal fd, the Canvas, or any display-list write path
(AVUI-RUN-007/013; [file 13, §14.3.7] stdio discipline extended across the boundary —
the process cannot leak to the frame because it holds no writable terminal handle at
all). Painting out-of-process happens only through the serialized view-model machinery
(AVUI-RUN-021), which widgets (D2) do not use in 1.0; a plugin's user-visible output
flows through structured results, provider samples, or diagnostics records — never
escape sequences.

### D9. Audit, diagnostics, and redaction

Every boundary lifecycle event — allowlist match/mismatch, qualification refused
(`out-of-process-isolated` entry under a 1.0 build), compat check, spawn, restart,
quarantine, crash, stop — is an auditable event with the entry's name, version, and
origin, written through the audit pipeline of [file 13, §14.4.4] and surfaced by `doctor`
and the inspector (AVUI-PLG-015). Diagnostics and audit payloads follow the normative
redaction policy of [file 14, §15.1.2]: user-safe summaries, sanitized detail, no secret
values, no provider payloads, traceback digests only (AVUI-OBS-007 discipline). Errors
raised by plugin work are wrapped with plugin-origin provenance, never replaced
(AVUI-PLG-024).

### D10. Versioning

Envelope protocol: major/minor negotiation at `HELLO` with AVUI-RUN-020 semantics.
Payload family: `avui.plugin/v1`, independently versioned per the "every payload family
carries its own versioned schema identifier" rule ([file 03, §4.2.6]). Framework
compatibility: the entry's `framework` range gates at `on_compat_check` before spawn
(AVUI-PLG-012). Registry-entry document: `avui.registry-entry/v1`; additions to the
boundary contract that require entry-schema evolution follow the schema's additive
evolution path (new optional members; closure retained), so a stale plugin never
corrupts a newer host and a stale host refuses a newer plugin with a diagnostic naming
both versions.

### D11. Explicit non-goals

- **No sandbox or authority reduction.** Process isolation contains faults, not
  authority; an isolated plugin process runs with the user's full privileges ([file 14,
  §15.2.2]). Documents MUST NOT describe the boundary as a security sandbox.
- **No signature verification or PKI in core.** Signature checking remains an optional
  external verifier gating the allowlist (AVUI-PLG-015).
- **No network-reachable plugin hosts.** The boundary is same-host, locally
  authenticated (D5); remote plugin execution is a different threat model
  ([file 14, §15.2.5]) and is out of scope.
- **No out-of-process widgets/transforms/themes in 1.0** (D2); no `VM_*`-based plugin
  painting path is reserved.
- **No new wire protocol, no second control interface** (AVUI-RUN-018; AVUI-CTL-011).
- **No ambient discovery** of plugin endpoints (AVUI-PLG-008/009 unchanged).

## Alternatives considered and rejected

1. **Implement the boundary in the current release.** Rejected: no consuming use case
   exists in either realization; freezing wire details without field experience is
   exactly what AVUI-PLG-014's `deferred` applicability avoids ([retained item 135];
   D-08). The escalation condition of D1 keeps the door explicit rather than shut.
2. **A dedicated plugin wire protocol beside Schema 4.1.** Rejected: violates
   AVUI-RUN-018 and duplicates the handshake, bounds, supervision, and serialization
   safety that already exist ([file 03, §4.2.6]).
3. **Mandatory out-of-process execution for all third-party entries.** Rejected:
   AVUI-RUN-015 forbids mandatory process-per-view/per-extension isolation, the frame
   contract makes widget isolation impractical (D2), and mandatory isolation would
   convert an optional containment tool into a deployment burden.
4. **Advertise the boundary as present (implement the classification as a loader).**
   Rejected by the capability-truth invariant: shipping the `out-of-process-isolated`
   label without a loader is the over-promising failure mode §14.3.4's trust-model prose
   warns against; D1 instead makes the refusal behavior and the advertisement mechanics
   precise.
5. **Extend `WidgetRegistration`-style registries per language instead of a shared
   contract.** Rejected: parity of the registry contract across realizations is a
   conformance requirement (AVUI-TEST-035's parity discipline), and AVUI-PLG-014's
   routing guarantee is only real if both realizations agree on the same frozen
   metadata — which is the shared schema's purpose (swarm task B03-P0).

## Compatibility impact

- **None in this change set.** No schema, catalog, or protocol surface changes; the
  reserved `trustIsolation` value and the refusal behavior are implementation posture.
- Future boundary work is additive by construction: new peer role and payload family on
  the existing envelope, new optional members if the entry schema ever needs them.
- Existing applications: unaffected. Applications carrying
  `out-of-process-isolated` entries against a 1.0 build see a registration-time refusal
  naming the entry and its origin — a diagnostic, not a regression.

## Affected canonical requirement IDs

- **AVUI-PLG-014** — retained; this ADR records the deferred boundary's design contract
  (D2–D10) and the precise optional-absence advertisement (D1). Statement text unchanged.
- **AVUI-PLG-013** — unchanged; D1's refusal rule composes with the trusted-code
  documentation duty.
- **AVUI-PLG-005/006/008/009/012/015** — unchanged; D5–D6/D9 reuse their semantics.
- **AVUI-RUN-015…023** — unchanged; reused as the transport and supervision substrate.
- **AVUI-RUN-024 / AVUI-CTL-020** — posture references for the local-only endpoint rule.
- **AVUI-CTL-016** — additive-evolution rule applied to the peer-role enum (D3).

## Affected chapter files (integration edits — applied by the batch integrator on
acceptance)

1. `docs/specs/13-persistence-plugins-observability.md` — §14.3.4: one paragraph recording
   the D1 refusal behavior for `out-of-process-isolated` entries on builds without the
   boundary and the capability-profile advertisement requirement (D2–D3 referenced, not
   restated).
2. `docs/specs/16-appendices.md` — glossary/Registry row: note the reserved
   `out-of-process-isolated` classification (Table 17.17 "Registry" entry already lists
   the seven-noun alias set; the discrepancy is recorded in the B03-P0 report, not edited
   here).
3. `python/avui` capability-profile publication — emit the D1 deviation entry
   (implementation follow-up; not part of this proposal's change set).

## Migration impact

None: no existing surface changes. Applications that already declare
`out-of-process-isolated` entries (none today; the value is reserved by the new shared
schema) see an explicit, diagnostic-named refusal instead of an undefined load — the
migration is the diagnostic itself.

## Acceptance record

```text
Decision ID: D1 (deferred external plugin boundary posture; design contract D2–D10)
Proposal path/commit: docs/decisions/ADR-0006-external-plugin-isolation-boundary.md
  (branch swarm/b03-p1)
Accepted outcome: PENDING — proposed; the coordinator is asked to accept as owner proxy
  with an acceptance record at batch integration, per the B03 pack process.
Owner/reviewer and date: —
Normative chapters/tables changed: none by this proposal; integration edits listed above
  are applied by the batch integrator on acceptance.
Schemas/catalogs/corpora changed: none by this proposal (the shared registry-entry schema
  of B03-P0 already carries the reserved classification this ADR assigns meaning to).
Compatibility/migration impact: none (see Compatibility impact).
Dependent tasks unblocked: I03 step 5 (precise deferred optional boundary recorded);
  future boundary implementation work, if accepted, inherits D2–D10 as its contract.
Rejected alternatives and why: as stated in the Alternatives section.
```
