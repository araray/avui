# ADR-0002: Validated configuration reload through the control plane (`config.reload`)

- **Status:** accepted (coordinator proxy, 2026-09-03; owner ratification review pending at — owner-ratified 2026-09-29 (P4: all ok)
  the B00 batch gate). Swarm B00/D1 reconciliation proposal; the normative chapter edits
  listed under "Affected chapter files" are applied by the batch integrator, not by this
  proposal.
- **Date:** 2026-09-03
- **Supersedes / reopens:** none — resolves a cross-chapter gap between
  [file 07, §8.3.4/§8.6.1, AVUI-CFG-023/AVUI-CLI-006] and the closed file-10 operation
  catalog rather than reopening a ratified decision.

## Context and new evidence

[File 07, §8.3.4] requires that all non-theme configuration change flows through an explicit
validated `reload` command (AVUI-CFG-023), and [file 07, §8.6.1, Table 8.10/8.11,
AVUI-CLI-006] requires `avui reload` to address the running instance only through an
explicitly configured control endpoint (`--control ADDRESS` or "the endpoint recorded in the
instance's state per [file 13]"), with no ambient instance discovery.

Three facts make the contract currently unimplementable as written:

1. **The closed operation catalog has no reload operation.** [File 10, §11.3.2, Table 11.5]
   is closed for 1.0 (AVUI-CTL-017) and contains none of `config.reload`, `reload`, or any
   equivalent; the shipped machine-readable catalog (`avui.control.operations/v1`) and the
   `avui.control/v1` envelope method enum match. A private `config.reload` wire method would
   violate AVUI-CTL-011 ("no second, privileged interface") and the capability-truth
   invariant, and AVUI-CTL-017's closure rule. Additive extension within `avui.control/v1` is
   explicitly the sanctioned evolution path (AVUI-CTL-016: "operations MUST be added only
   additively").
2. **File 13 defines no instance-state endpoint record.** [File 07, Table 8.10] and
   AVUI-CLI-006 defer endpoint discovery to "the endpoint recorded in the instance's state
   per [file 13]", but [file 13, §14.1.2] specifies only `<app>.lock` (containing an instance
   ID), the snapshot files, and per-instance snapshot variants. No control endpoint is
   recorded anywhere, so one half of the addressing contract names a record that does not
   exist.
3. **The audit contract already requires reload records the event set cannot express.**
   AVUI-OBS-018 ([file 13, §14.4.4]) mandates that the operator audit log record
   "configuration reloads" as `avui.audit/v1` records, and [file 13, Table 14.12] already
   gives plugins an `on_reload` hook whose stated failure semantics are "reload rejected for
   that plugin's contributions; prior state retained". But the closed audit `event` set of
   Schema 11.2 ([file 10, §11.7.3]) contains no reload event, and Table 11.5 has no operation
   that could originate one.

AVUI-CFG-023 and AVUI-CLI-006 are `core-1.0` rows tracked in [file 15] (AC-CONFIG family,
acceptance scenarios "reload accept/reject matrix" and "reload accept/reject via CLI"); the
`docs/progress_matrix.md` rows record both as blocked precisely on this reconciliation. This
ADR settles the contract so the normative chapters, schemas, and later implementation can be
brought into agreement without inventing an unadvertised endpoint.

## Decision

### D1. Canonical operation name, target, and envelope admission

The operation is named **`config.reload`**, added additively to Table 11.5 within
`avui.control/v1` (no envelope major bump; AVUI-CTL-016). Other spellings (`reload`,
`app.reload`, `configuration.reload`) are not defined and MUST NOT be used in wire surfaces.

- **Target:** the application scope only — `avui://app/{app}`. There is no per-View or
  per-widget reload; the unit of change is the validated document.
- **Side-effect level:** **S3 critical.** Provider-restart deltas stop and respawn managed
  provider processes ([file 06, Table 7.3]) and clear last-good sample state; view-rebuild
  deltas tear down and remount widget subtrees. This is destructive potential in the exact
  sense of the S3 taxonomy, so full consent routing applies.
- **Required capability:** a new fourteenth scoped grant **`config.reload`**
  ([file 10, Table 11.11]), scoped per application address, deny-by-default, separately
  revocable and independently audited. It is deliberately *not* folded into
  `lifecycle.control`: that grant confers stop/pause/quarantine authority, and overloading it
  would make revoking an agent's lifecycle authority simultaneously break (or leave silently
  usable) configuration mutation. Adding a grant is additive capability-matrix evolution and
  requires a matching [file 14, §15.2] trust-profile matrix row.
- **Idempotency:** not idempotent (a provider-restart delta re-executes its restart);
  retries use the envelope `idempotencyKey` of Schema 11.1.
- **Timeout:** default 60 s, bounds 5–300 s (server-side validation and classification run on
  a bounded worker inside this budget; they never block the UI writer).
- **Cancellation:** cooperative, like `snapshot.restore`.
- **Result schema:** `ConfigReloadResult`, defined in D4.

### D2. Request schema (`avui.control.config.reload/v1`)

The envelope `arguments` object is exactly:

```json
{
  "document": { "…": "canonical avui.app/v1 document, exact JSON" },
  "documentDigest": "sha256:…",
  "allow": { "providerRestart": false, "viewRebuild": false }
}
```

- `document` is the **canonical serialization** of the new configuration document — the same
  canonical form `avui config normalize` emits, with `--set` interpolation values already
  applied. The document, not a client-computed delta, is what is transmitted; see D3.
- `documentDigest` is the SHA-256 of the canonical serialization of `document`, letting the
  receiver reject a truncated or transcoded payload before validation.
- `allow.providerRestart` (default `false`) admits deltas classified `provider-restart`;
  `allow.viewRebuild` (default `false`) admits deltas classified `view-rebuild`. Omitted
  keys equal `false`. There is no way to admit a `restart-required` delta.

The request/result schema is published as a new JSON Schema
**`avui.control.config.reload/v1`** (arguments and `ConfigReloadResult`), sibling to the
other control-plane schemas and republished as a skeleton in [file 16, §17.4].

### D3. Validation and classification: both sides, server-authoritative

**Client side (CLI).** `avui reload <config>` loads the document and runs the complete
ten-stage validation pipeline of [file 07, Table 8.8] *before any transmission* — this is the
existing AVUI-CLI-002 cross-cutting rule, and the non-executing tooling posture of
AVUI-CFG-028 is preserved (validation executes nothing). A document that fails local
validation is a content failure (exit 1) and nothing is sent. The CLI applies `--set`
interpolation, then sends the canonical validated document in the envelope above.

**Server side (running instance) — authoritative.** The instance never trusts the client's
validation verdict (security checked at the final action point): it revalidates the received
document through the same pipeline under the *instance's* profile, trust stance, and roots,
then computes the delta against the instance's own running configuration and classifies every
change. The instance is the only authoritative holder of the running configuration, so
client-side diffing would be racy and would widen read grants for no benefit. The CLI's local
pass exists to fail fast and to keep the no-unvalidated-execution-path property of
AVUI-CLI-002; it confers no authority.

**Reinterpretation recorded for AVUI-CLI-006.** The sentence "MUST signal that instance with
the validated delta of AVUI-CFG-023" is settled as: the CLI signals with the *validated
canonical document*; the **validated delta** is computed and classified by the instance, and
the operation result reports it. This is the only race-free reading and is listed as a
wording-alignment integration edit; the requirement's observable behavior (validated change,
atomic application, separate accept/reject reporting) is unchanged.

### D4. Delta classification and the exact report shape

Every changed document path is classified into exactly one of four closed classes:

| Class | Contents | Application behavior |
|---|---|---|
| `live-safe` | `settings` scalars, keymap entries, theme references, scheduling scalars (`interval`, `stale_after`, `max_parallel`) of an *unchanged* provider identity, scalar widget property declarations | Applied in one writer-serialized transaction; no lifecycle transitions; binding topology untouched |
| `provider-restart` | kind/argv/URL/parser/buffer declarations of an existing provider identity change | Only when `allow.providerRestart`. The provider traverses the explicit `STOPPED → STARTING` re-start edge of [file 06, Table 7.3] with the managed process-tree cleanup of [file 06]; last-good sample state is cleared; bindings keep their topology and go stale-until-first-sample |
| `view-rebuild` | adding or removing a View; reparenting containers *within* one View | Only when `allow.viewRebuild`. The affected View is unmounted and rebuilt from the new document; focus inside a rebuilt View resets to its declared initial focus; widgets outside the rebuilt View are untouched |
| `restart-required` | application identity, profile, trust stance, control enablement, persistence declarations, secret-reference set, package lock/plugin graph, provider identity add/remove, binding topology changes | Always rejected with remediation naming restart; never applied |

`view-rebuild` is deliberately restricted to whole-View granularity: cross-View reparenting
changes the graph-reconstruction surface that [file 07, §8.3.4] reserves for restart, and is
classified `restart-required`.

`ConfigReloadResult` is exactly:

```json
{
  "generation": 12,
  "outcome": "applied",
  "applied":   [ { "path": "settings.target_fps", "action": "updated",
                   "classification": "live-safe", "detail": "60 -> 30" } ],
  "rejected":  [],
  "diagnostics": [ { "code": "AVL-EXAMPLE", "severity": "warning",
                     "message": "bounded single-line text", "location": "doc.yaml:14:3" } ]
}
```

- `generation` (uint64) is the application-local configuration generation; it advances only
  on `applied` and is returned unchanged on `rejected`.
- `outcome` is `applied` or `rejected`. **A rejected delta is a completed operation, not a
  failed one**: the envelope result `status` is `completed` with `value` = the
  `ConfigReloadResult` above. Rejection is a deterministic, audited evaluation outcome —
  modeling it as `failed` would misreport a healthy instance as malfunctioning.
- `applied` and `rejected` report changes **separately** (AVUI-CLI-006): on `applied`,
  `applied` lists every change and `rejected` is empty; on `rejected`, the reverse. Every
  entry carries its classification, so a CLI can always explain *why* nothing happened.
- Ordering is deterministic: canonical document path order (byte-wise on the dot-path).
- Bounds: at most 4,096 change entries and 256 diagnostics per result (overflow of the change
  list truncates deterministically with a final entry whose `detail` names the truncation
  count); `path` ≤ 1,024 bytes; `detail` ≤ 256 Unicode scalar values, single-line, sanitized
  (no secret values, no control characters — [file 14, §15.1.2] rules apply); diagnostics use
  the existing lint-shaped record of Schema 8.3 ([file 07, §8.5.3]).

### D5. Atomicity, preservation, and rollback

The validated delta is applied as **one writer-serialized transaction** (AVUI-CFG-023): every
prior value is captured first, any failure during application rolls back the attempted
fields, and the generation advances only after a successful commit — the same discipline as
`snapshot.restore` ([file 10, §11.3.2]). A rollback is a *failed* envelope result carrying the
structured error `config.reload.failed` (new code, D9; category `config`, retryable yes after
correction); the instance is left exactly as it was.

Preservation rules per surface:

- **Focus:** focus is held by stable ID. Widgets whose stable ID survives the delta keep
  focus; lost focus falls back to the containing View's declared focus order with a
  diagnostic naming the old address. Focus is never silently dropped.
- **Provider/model state:** `live-safe` scheduling changes preserve freshness history and
  last-good samples; `provider-restart` clears last-good and restarts the freshness window
  (a fresh acquisition cycle, per [file 06, Table 7.3]); models and bindings are never
  destroyed by a reload (their topology is `restart-required`).
- **Persistence:** snapshot machinery is untouched. Persistence *declaration* changes are
  `restart-required`, so a reload can never make snapshot semantics diverge mid-run.
- **Approvals:** pending approval objects are retained across a reload and revalidated at
  their ordinary dispatch point; an approval whose target command disappeared resolves as a
  recorded denial with reason, never as an implicit grant.
- **Active watches:** watches on surviving addresses continue; when a rebuilt View recreates
  a widget with the same stable ID, the watch resumes with a generation-change event. A watch
  whose target address is removed is terminated with a terminal change event naming the
  removal — never silently dropped.
- **Plugins:** the `on_reload` hook of [file 13, Table 14.12] is invoked during the
  transaction. A plugin hook failure rejects the whole delta — the hook's documented
  semantics are "reload rejected … prior state retained" — reported as a `rejected` outcome
  with a diagnostic naming the plugin; only if the abort itself cannot restore prior state
  does it escalate to the `config.reload.failed` rollback path.
- **Runtime resources:** provider worker processes and timers stopped by a `provider-restart`
  delta go through the ordinary exhaustive teardown of [file 03, §4.3.3] / [file 06]; no
  reload-specific cleanup path exists.

### D6. Endpoint addressing and the instance-state record (closes the file-13 gap)

The `config.reload` operation is served only over an **explicitly declared local control
endpoint**. There is no ambient discovery of any kind: the CLI never scans ports, processes,
environment variables, or home directories.

1. **Declaration.** The running instance exposes the endpoint only when its document declares
   it, under the existing `control:` section ([file 07, §8.6.3]):

   ```yaml
   control:
     endpoint:
       enabled: true
       # path: optional explicit path; default <app>.control.sock in the
       # instance's state directory (next to <app>.lock)
   ```

   The key validates exactly like the MCP/AHP enablement blocks: a validation error under any
   profile that declares no control plane and under an inspect-only or restricted trust stance
   (AVUI-CLI-013). Default is disabled; no scaffolding or preset turns it on.

2. **Instance-state record.** [file 13, §14.1.2] gains one defined artifact, the
   **`avui.instance/v1` record**, written atomically (same temp/rename discipline as
   AVUI-SER-010) beside the lock file when the endpoint is enabled, and removed at clean
   exit:

   ```json
   { "schema": "avui.instance/v1",
     "instanceId": "inst_01JZK4M6T4",
     "pid": 4311,
     "startedAt": "2026-09-03T10:14:03.512Z",
     "endpoint": { "path": "/home/u/.local/state/avui/notes/notes.control.sock" } }
   ```

   A stale record (dead PID, refused connect) is an environment fault reported by the CLI;
   `doctor` may report staleness, and nothing but the owning instance ever writes or removes
   its own record.

3. **Transport and security.** The endpoint is a local Unix-domain socket (POSIX) or named
   pipe (Windows) created mode `0600` inside the `0700` state directory, speaking the shared
   framed envelope of [file 03, Schema 4.1] with the `host-client` role and `HOST_OP` frames
   carrying `avui.control/v1` envelopes — the exact machinery `avui-host` already uses, so no
   new wire protocol exists. Same-user peer credential verification (SO_PEERCRED / pipe SID)
   is required before any envelope is read. No network listener is ever opened (the
   AVUI-CTL-020 local-posture rule applies to this endpoint a fortiori).

4. **CLI addressing.** `avui reload` resolves its target in exactly two steps: `--control
   ADDRESS` if given, else the `endpoint.path` of the `avui.instance/v1` record in the
   application's state directory. If neither yields a reachable endpoint: exit 2, instance
   untouched. The CLI authenticates as an **internal consumer** — reserved session
   `internal`, `adapter: "internal"` ([file 10, §11.7.3]) — and passes the same capability
   checks as any other consumer, differing only in transport and trust stance
   (AVUI-CTL-011): a same-user, locally-verified peer holding an endpoint the instance chose
   to expose is granted `config.reload` on the application scope; every external agent
   session needs the explicit grant plus S3 consent routing.

### D7. Capability, audit, and revocation points

- **Dispatch check:** the `config.reload` grant is checked at envelope dispatch, after
  argument validation and before queue submission ([file 10, §11.7.1]); the check result is
  itself an auditable `capability.check` event.
- **Final-action check:** the grant is checked **again on the runtime writer immediately
  before the application transaction**. Revocation between admission and application aborts
  with `capability.denied` before any mutation; a transaction already committed is never
  half-reverted by a later revocation.
- **Consent:** for external agent sessions this is an S3 operation and routes through the
  approval overlay with a redacted delta summary (changed paths and classifications, never
  values derived from secrets) and the standard data-handling statement ([file 10, §11.7.2]).
  The internal CLI consumer over the same-user local endpoint is exempt from overlay
  presentation by transport trust stance, but is fully audited.
- **Audit:** a new closed-set audit event **`config.reload`** joins Schema 11.2's `event` set
  (additive; AVUI-CTL-023). Every terminal attempt — applied, rejected, failed, denied —
  emits one correlated record with `payloadDigest` committing to the pre-redaction received
  document. As with `data.export` ([file 13, §14.2.2]), the stored record retains no raw
  document payload: identity comes from the session/client fields, integrity from
  `payloadDigest`. This closes the AVUI-OBS-018 gap for both internal and external reloads.

### D8. Recording, replay, and observability interaction

- **Protocol recordings:** `config.reload` envelopes and results are captured in `protocol`
  sections of `avui.record/v1` ([file 13, §14.2.2]) through the ordinary redaction pipeline.
  On replay, `config.reload` joins the verified-stub set of [file 10, §11.8.2] — the recorded
  result is asserted against `ConfigReloadResult` and **not re-applied** to the replayed
  runtime (a replay must not mutate the replayed configuration; determinism of replay is the
  point). Live re-execution remains available only behind the existing explicit opt-in flag
  recorded in replay metadata. This adds one member to the §11.8.2 stub list (integration
  edit).
- **Application-stream recordings:** no change. The recording header already carries a
  configuration digest ([file 13, §14.2.1]); a reload during a recorded run changes the
  digest basis for subsequent frames, which the existing frame-by-frame diff reports honestly
  as the first divergent frame if a replay uses a recording made across a reload. Recording a
  run that reloads is therefore representable but replay-verification across the boundary is
  expected to diverge unless the replayed configuration path is identical — this is documented
  behavior, not a defect.
- **Observability:** reload count, per-classification counts, apply/rollback duration, and
  generation join the Table 14.20 metrics set ([file 13, §14.4.1], AVUI-OBS-002), surfaced
  through `doctor` and the inspector providers/control views.

### D9. Error codes

One new code joins Table 17.16 (parity-checked per AVUI-TEST-035):

| Code | Category | Retryable | Meaning |
|---|---|---|---|
| `config.reload.failed` | config | yes (after correction) | The validated delta failed during application and was rolled back; instance state unchanged; carries the first failing path and lifecycle state |

Rejection, denial, unresolvable target, unsupported envelope version, timeout, and
cancellation reuse the existing closed codes (`validation.failed`, `capability.denied`,
`consent.required`/`consent.denied`, `address.unresolvable`,
`envelope.unsupported-version`, `operation.timeout`, `operation.cancelled`). No other new
code is defined.

### D10. CLI behavior (`avui reload`)

Flags (Table 8.11 additions beyond the existing `--set`, `--no-shell`, `--control`,
`--format`): `--allow-provider-restart` and `--allow-view-rebuild` (boolean, default false),
mapping onto the request `allow` object. There is no flag that admits `restart-required`
deltas.

Exit codes (AVUI-CLI-003 mapping, stable):

| Exit | Condition |
|---|---|
| 0 | `outcome: "applied"` |
| 1 | Local validation failure, or `outcome: "rejected"` (instance unmodified) |
| 2 | Usage/environment: missing document argument, no reachable endpoint (`--control` absent and no valid `avui.instance/v1` record), connection refused/lost, envelope `envelope.unsupported-version` or malformed response, transport timeout, `operation.cancelled` |

`--format json` (mandatory option per Table 8.11) prints the machine-readable result: the
decoded `ConfigReloadResult` verbatim plus `traceId` and the resolved endpoint path. The
default human format prints one line per applied/rejected change and the final outcome line.
On exit 2 the diagnostic names the failing step (resolve / connect / handshake / transmit /
decode); no partial result is printed.

Malformed and unsupported-version behavior: an instance that receives an
`arguments` payload violating `avui.control.config.reload/v1` (bad digest, over-limit size or
depth, a value outside the closed `allow` vocabulary — the arguments object is closed, so
unknown `allow` members are validation failures, not ignored extensions) answers
`validation.failed` before any capability check result is acted on ([file 10, §11.3.1]); the
CLI maps it to exit 1 with the structured diagnostic. An instance whose catalog lacks
`config.reload` answers `validation.failed` with the closed-method diagnostic; the CLI
reports exit 2, because a peer too old to know the operation is an environment fault, not a
content failure. `envelope.unsupported-version` remains reserved for an unknown envelope
*major* version and likewise maps to exit 2. A CLI receiving an unparseable response exits 2.

### D11. Limits (resource ceilings recorded per [file 14])

[file 14] owns resource limits but publishes them per mechanism (bounded-resources rule B4,
§15.2.1) rather than in one table, so these ceilings are declared here and recorded in file
14 by the integration edit below:

| Quantity | Limit | Rationale |
|---|---|---|
| Serialized request (whole envelope) | 16 MiB | Matches the include-expansion ceiling of [file 07, §8.3.1]; a per-operation override of the 256 KiB default envelope ceiling, declared in the operations catalog entry and the capability profile |
| `arguments.document` canonical JSON depth | 64 | Matches validation-pipeline structural depth bounds |
| Change entries per result | 4,096 | Deterministic truncation with a named final entry |
| Diagnostics per result | 256 | Matches lint-report bounds of Schema 8.3 |
| `detail` strings | 256 Unicode scalars, single-line, sanitized | [file 14, §15.1.2] |
| Operation timeout | 60 s default, 5–300 s bounds | Validation/classification on a bounded worker inside the budget |

Oversized or over-deep requests are rejected atomically before any capability check result is
acted on; nothing is partially parsed into effect.

## Alternatives considered and rejected

1. **`command.invoke` on a registered framework command.** Rejected: command exposure is
   deny-by-default `local`, commands are application-declared or registered framework
   commands ([file 04, §5.6.7]; the registry note at [file 16, §17.2.2]), and a
   lifecycle-grade configuration mutation hidden behind the command bridge would blur the S3
   consent semantics and make the grant model dishonest (`command.invoke` is scoped per
   command name, not per application configuration).
2. **A private CLI↔instance wire protocol beside the control plane.** Rejected: violates
   AVUI-CTL-011 ("no second, privileged interface") and hides the operation from audit,
   consent, and recording.
3. **File-watcher-driven reload of the whole document.** Rejected by AVUI-CFG-022: live hot
   reload is limited to theme/style documents in 1.0 precisely because broader change needs
   the validated-delta discipline.
4. **Client-computed delta (CLI fetches the running config via `get`, diffs, sends the
   delta).** Rejected: racy against concurrent instance-side change, requires widening read
   grants to the CLI, and duplicates the authoritative diff. The instance computes the delta
   (D3).
5. **Side-effect level S2.** Rejected: `provider-restart` deltas stop and respawn managed
   processes and clear last-good state; S2's "changes only validated properties" reading
   would route a process-restarting operation past overlay consent.
6. **Reusing the `lifecycle.control` grant.** Rejected (D1): conflates stop/pause authority
   with configuration mutation and couples unrelated revocation decisions.
7. **Recording the endpoint in the lock file itself.** Rejected: `<app>.lock` is an advisory
   lock for snapshot writer serialization (AVUI-SER-012); overloading it would couple the
   persistence concurrency contract to the control plane. A separate `avui.instance/v1`
   record keeps each artifact single-purpose and lets instances run with persistence disabled
   (`--no-persist`) while still exposing a reload endpoint.

## Compatibility impact

- **Wire compatibility:** purely additive — one method enum value, one catalog entry, one
  grant, one audit event, one error code, one result schema. All 17 existing operations,
  fixtures, and corpora are unchanged (AVUI-CTL-016 satisfied).
- **No production implementation is included in this change.** The operation is specified;
  dispatch, endpoint serving, delta classification, and CLI wiring are follow-up work after
  the integrator applies the normative edits.
- **Existing CLI/instance pairs:** an old CLI against a new instance works (it simply never
  sends `config.reload`); a new CLI against an old instance gets the closed-method
  `validation.failed` and exits 2 with a "peer does not support reload" diagnostic (D10).

## Affected canonical requirement IDs

- **AVUI-CFG-023** — realized through `config.reload`; statement text needs no change.
- **AVUI-CLI-006** — "validated delta" wording aligned per D3; observable behavior unchanged.
- **AVUI-CTL-016/017** — additive catalog/envelope extension exercised as designed.
- **AVUI-CTL-018** — S3 consent routing applies to external sessions.
- **AVUI-CTL-021** — grant matrix grows from thirteen to fourteen grants.
- **AVUI-CTL-023 / AVUI-OBS-018** — new `config.reload` audit event closes the reload-audit
  gap OBS-018 already requires.
- **AVUI-CLI-013** — `control.endpoint` enablement validated under the existing rule.
- **AVUI-PLG-011 / [file 13, Table 14.12]** — `on_reload` hook failure semantics honored by
  the transaction.
- **AVUI-REL-007/008** — `config.reload.failed` carries the Schema 15.1 structured context.

## Affected chapter files (integration edits — applied by the batch integrator)

1. `docs/specs/10-agent-control-protocols.md` — add `config.reload` row to Table 11.5; add
   the operation prose subsection (D1–D5, D7, D9); add `config.reload` to the Schema 11.2
   closed event set; add `config.reload` to the Table 11.11 grant matrix (fourteenth row);
   add `config.reload` to the §11.8.2 replay-stub list; note the internal-consumer CLI grant
   posture.
2. `docs/specs/13-persistence-plugins-observability.md` — define the `avui.instance/v1`
   record in §14.1.2 (D6.2); add reload metrics to Table 14.20 (D8).
3. `docs/specs/07-declarative-cli.md` — add `control.endpoint` to the §8.6.3 enablement
   keys; add `--allow-provider-restart` / `--allow-view-rebuild` rows to Table 8.11; align
   the AVUI-CLI-006 statement wording per D3; add the worked CLI exit-code rows to the
   §8.6.1 reload row.
4. `docs/specs/14-quality-security-portability.md` — add the `config.reload` grant row to
   the §15.2.2 trust-profile permission matrix; record the D11 ceilings (per-operation
   16 MiB envelope override, request depth, report-entry bounds) under the §15.2.1
   bounded-resources rule.
5. `docs/specs/16-appendices.md` — extend the Schema 17.5 method enum; add the
   `avui.control.config.reload/v1` request/result skeleton; add `config.reload` to the
   Schema 17.6 event-set description; add `config.reload.failed` to Table 17.16.
6. `schemas/avui.control.v1.schema.json` — add `config.reload` to the `method` enum.
7. `schemas/avui.control.operations.v1.json` — add the `config.reload` catalog entry
   (S3, `config.reload` grant, non-idempotent, 60 s (5–300 s), cooperative, result schema
   `ConfigReloadResult`, per-operation envelope ceiling 16 MiB).
8. New `schemas/avui.control.config.reload.v1.schema.json` — arguments + `ConfigReloadResult`.
9. `python/avui/schemas/` generated copies and the C++ generated control artifacts —
   regenerate (central generated artifacts; integrator-owned).
10. `python/avui/control/operation_catalog.py` and `cpp/src/control/operation_catalog.cpp` —
    add the catalog entry (implementation follow-up; not part of this proposal's change set).
11. `docs/progress_matrix.md` — update AVUI-CFG-023 / AVUI-CLI-006 rows once the normative
    edits land.

## Migration impact

None for existing users: no existing surface changes, and the endpoint is disabled by
default. Applications that want live reload opt in with one `control.endpoint` block;
operators gain a new grant to (not) award agent sessions. Instance records appear only for
opting instances and are removed at clean exit; a crash-orphaned record is inert (its
endpoint is gone) and reported by `doctor` as stale.

## Acceptance record

```text
Decision ID: D1 (reload operation contract)
Proposal path/commit: docs/decisions/ADR-0002-config-reload-operation.md (branch swarm/b00-D1, commit 3d66240)
Accepted outcome: ACCEPTED as proposed, with the integration edits of its "Affected chapter files" section applied at batch integration.
Owner/reviewer and date: batch coordinator accepting as owner proxy, 2026-09-03 (swarm pack 06-owner-decisions process; subject to owner ratification review at the B00 batch gate).
Normative chapters/tables changed: listed in "Affected chapter files" (applied by the batch integrator).
Schemas/catalogs/corpora changed: listed in "Affected chapter files" (applied by the batch integrator).
Compatibility/migration impact: as stated in the proposal's Compatibility/Migration sections.
Dependent tasks unblocked: B02-L1…L3 reload implementation; B02 CLI registration
Rejected alternatives and why: as stated in the proposal's Alternatives section.
```
