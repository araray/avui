## 14. Persistence, Plugins, Observability, and Developer Experience

**Document control:** version `1.0.0-draft.0`; status: draft; master file `13-persistence-plugins-observability.md` of the 17-file Markdown master set; depends on files 02 (stable IDs, `avui://` addressing), 03 (headless deterministic mode, fake clock, single-writer invariant), 06 (provider/command runtime semantics), 07 (config/snapshot schema separation, CLI `record`/`replay`/`doctor` surface, `--state`/`--no-persist` flags), 08 (tag queries, tag-scoped telemetry semantics), 09 (agent/REPL session persistence field set and sensitivity classes), and 10 (audit record schema and event meanings, protocol capture set, capability profile); feeds file 14 (redaction policy enforcement points, trust-profile permission matrix), file 15 (observability acceptance scenarios, reference application catalog), and file 16 (schema appendices, checklists).

- **Last change:** 2026-08-31 — persistence-key resolution clarification (see §14.5).
- **Change summary:** specified the `avui.snapshot/v1` JSON-only snapshot envelope (Schema 14.1) with opt-in declared fields, sensitivity classes (Table 14.1), migrations, two-phase restore timing, and the unknown stale-ID policy; specified snapshot storage mechanics with platform-appropriate locations (Table 14.3), atomic writes, last-known-good backup, locking, and file modes 0600/0700; specified export as distinct from snapshots with formula sanitization and overwrite confirmation; realized agent/REPL session persistence integration with the save/migrate/restore worked example including a stale-ID case; owned record/replay file format and mechanics for application streams (N-35) and protocol traffic (N-60); specified typed registries with the registry entry schema (Table 14.9), duplicate-registration and override diagnostics, controlled discovery with lifecycle hooks (Table 14.12), plugin trust and supply-chain metadata, dependency injection with service scopes (Table 14.15), public API classification with SemVer and targeted deprecations, the structured exception hierarchy, and stdio discipline; specified the observability signal matrix (Table 14.20), the visual dev inspector, the bounded time-travel debug buffer, tag-scoped telemetry emission, the operator audit log storage envelope (Schema 14.2) with retention and integrity mechanics, and the documentation/executable-examples obligation.

This chapter owns four mechanism families that make an AVUI application operable over time: durable state (snapshots and exports), reproducibility (record and replay), extensibility (registries, plugins, dependency injection), and introspection (observability signals and developer tooling). The ownership boundaries are explicit [RAT §4]. Config/snapshot *schema* separation is owned by [file 07, §8.2.4] through AVUI-CFG-032; this chapter owns the snapshot envelope, storage mechanics, and restore behavior [SRC-C D-19]. The session persistence *field set* for the agent/REPL profile is owned by [file 09, Table 10.10]; this chapter owns the envelope that carries it. Protocol audit *event meanings* and the audit record schema (`avui.audit/v1`, [file 10, Schema 11.2]) are owned by file 10; this chapter owns audit-log storage, retention bounds, rotation, and integrity mechanics. The normative redaction policy is owned by [file 14]; this chapter defines the points at which redaction filters run — before snapshot writes, before recording writes, before audit writes, and before crash-report assembly — and mandates their invocation. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter allocates the `AVUI-SER`, `AVUI-PLG`, `AVUI-OBS`, and `AVUI-MAINT` areas.

### 14.1 Snapshots and State Persistence

#### 14.1.1 The `avui.snapshot/v1` schema: opt-in fields, sensitivity, migrations, restore

A snapshot is machine state: the values an application chooses to carry across restarts, serialized under the JSON-only `avui.snapshot/v1` schema [retained item 120; D-19; RAT §8]. It is a separate schema family from `avui.app/v1` configuration (AVUI-CFG-032): configuration describes what an application *is*; a snapshot records what it *was doing*. YAML snapshots are not supported, because snapshots are produced and consumed by machines, not authored [RAT §8].

Persistence is opt-in at field granularity. A configuration document declares persistable state under its `persistence:` section ([file 07, §8.2.1]) as a list of `{key, type, default, sensitivity}` entries, and only declared fields are ever serialized; no runtime state leaks into a snapshot by default. The configuration spelling is `<stable-id>.<field-key>` and resolves the longest stable-ID prefix, so stable IDs containing dots remain unambiguous. Snapshot entries address objects by the resolved stable IDs only: explicit selectors used at runtime are resolved to stable widget/provider IDs at capture time, object-local field keys are stored beneath those IDs, and structural paths or unresolved dotted configuration spellings are never persisted (AVUI-DOM-006, AVUI-DOM-007). This is what keeps snapshots valid across re-layout and reordering, and it is what makes the stale-ID policy below well-defined.

Every declared field carries one of four sensitivity classes, shared with [file 09, Table 10.10]:

**Table 14.1 — Snapshot field sensitivity classes**

| Class | Meaning | Persistence rule |
|---|---|---|
| `public` | No confidentiality concern (timestamps, counts, geometry). | Persisted verbatim. |
| `internal` | Operational state of low sensitivity (layout ratios, active view, provider selection). | Persisted verbatim; excluded from `inspect` output shown to lower trust stances. |
| `sensitive` | May contain user- or agent-supplied confidential content (prompt history, drafts, remembered approvals). | Persisted only after configured secret-pattern redaction filters run; matched entries are excluded, not masked-with-recoverable-content. |
| `secret` | Credentials and tokens. | Never persisted in any form; exists only as an N-38 secret-provider reference ([file 07, §8.3.2]). A secret value reaching the serializer is a defect of the highest severity class. |

**Schema 14.1 — Snapshot envelope skeleton (`avui.snapshot/v1`)**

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

Field contract: `$schema` (string, required) is the envelope schema identifier; a loader rejects an unknown envelope major version without partial restore. `snapshot_id` (string, required) is unique per written snapshot. `app` (string, required) binds the snapshot to one application identity; a snapshot whose `app` does not match the loading application is rejected with a diagnostic rather than applied. `created_ms` (integer, required) is a wall-clock timestamp used for display and retention accounting only — never for scheduling, per AVUI-RUN-037. `sections` (object, required) carries one entry per declared section schema (for example the `avui.session/v1` profile of [file 09, Schema 10.1]); each entry names its own `schema` and integer `version`, and holds only opt-in declared `fields`. `integrity.digest` (string, required) commits to the canonical serialization of everything except the `integrity` object itself, so corruption and truncation are detected before any value is applied.

Migrations are per-section and versioned. Each section schema registers a monotonic integer version and a migration chain of pure functions `v(n) → v(n+1)`; loading a snapshot written at version `n` against a runtime at version `n+k` applies the chain in order, and the migrated result is re-validated against the current section schema before use. A snapshot section whose version is *newer* than the runtime understands is not guessed at: the section is skipped with a diagnostic naming the section, its version, and the supported range. Migrations run at load time, in memory; the on-disk file is rewritten at the migrated version only on the next save, so a failed migration never destroys the last readable state.

Automatic startup restore is two-phase, which fixes its timing unambiguously. Phase one runs before tree construction: declared field values are made available to builders so that constructors can seed initial state (for example a table's column widths). Phase two runs after the widget tree is mounted and before the first interactive frame is presented: remaining values are applied to mounted objects by stable ID (for example scroll anchors, focus hints, layout ratios). Deferring automatic startup restore until later than the first interactive frame is forbidden, because it would present one frame of wrong state to the user.

The explicit control-plane `snapshot.restore` operation of [file 10, Table 11.5] is a separate live lifecycle action, not a delayed startup restore. It is permitted only under that chapter's S3 consent and `lifecycle.control` rules. The runtime validates and migrates the retained snapshot before mutation, applies declared fields on the single writer as one rollback-capable transaction, and advances a restore generation only after successful application. It does not reconstruct the widget tree or retroactively claim first-frame semantics. `snapshot.capture` likewise reuses the declared-field, stable-ID, redaction, bounded-storage, and atomic-write machinery of this chapter; its application or active-View target determines the retained snapshot scope used by a later exact-target live restore.

The unknown stale-ID policy is lenient by design: a snapshot entry addressing an ID absent from the current tree — because the configuration changed, a widget was renamed, or a plugin was removed — is ignored with a diagnostic that names the stale ID and the section it came from; stale entries are counted and listed through the `inspect` tooling of [file 07, §8.6.1]. Stale entries are never an error and never block restore, and undeclared or unparseable values fall back to the field's declared `default`. Symmetrically, declared fields missing from the snapshot (first run, older snapshot) also receive their declared defaults. A snapshot is therefore always safe to load against a newer configuration: the worst case is defaults plus diagnostics, never a crash and never silently fabricated state.

**Table 14.2 — Normative requirements: snapshot schema and restore**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SER-001 | Snapshots MUST be serialized as JSON conforming to `avui.snapshot/v1` (Schema 14.1); YAML snapshot serializations MUST NOT be accepted or produced. | Schema validation test | core-1.0 | retained item 120; D-19; [RAT §8] |
| AVUI-SER-002 | Only fields explicitly declared under `persistence:` MUST be serialized into a snapshot; undeclared runtime state MUST NOT appear in snapshot output. | Unit or property test (declaration-coverage sweep); Soak, fuzz, or failure-injection run (state-mutation fuzz vs. snapshot diff) | core-1.0 | retained item 120; D-19 |
| AVUI-SER-003 | Snapshot entries MUST address persisted objects by stable IDs; selectors MUST be resolved to stable IDs at capture time, and structural paths MUST NOT be persisted (AVUI-DOM-007). | Unit or property test; API surface inspection | core-1.0 | retained item 120; retained item 125 |
| AVUI-SER-004 | Every declared persistence field MUST carry a sensitivity class from Table 14.1; `sensitive` fields MUST pass configured redaction filters before write, and `secret`-classified values MUST NOT be persisted in any form. | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | core-1.0 | retained item 120; [SRC-C N-38]; D-19 |
| AVUI-SER-005 | A loader MUST validate a snapshot against Schema 14.1, including `app` binding and `integrity.digest`, before applying any value; a failed validation MUST reject the snapshot without partial restore. | Schema validation test; Unit or property test (corruption fixtures) | core-1.0 | retained item 120; retained item 121 |
| AVUI-SER-006 | Section schemas MUST be versioned with monotonic integer versions and registered migration chains; loading MUST apply migrations in order and re-validate the migrated section; a section with a newer unsupported version MUST be skipped with a diagnostic, never partially applied. | Unit or property test (migration-chain fixtures); Schema validation test | core-1.0 | retained item 120; retained item 111 |
| AVUI-SER-007 | Automatic startup restore MUST be two-phase — builder-available values before tree construction, ID-addressed application after mount — and MUST complete before the first interactive frame is presented. Explicit live `snapshot.restore` is governed separately by [file 10, Table 11.5] and MUST use the validated writer-serialized rollback-capable transaction described above. | Acceptance scenario run (restore-timing scenario); Headless golden display-list test | core-1.0 | retained item 120 |
| AVUI-SER-008 | Snapshot entries addressing absent stable IDs MUST be ignored with a diagnostic naming the stale ID and section, MUST be counted and listed through inspection tooling, and MUST NOT fail or block restore; missing declared fields MUST receive their declared defaults. | Acceptance scenario run (stale-ID worked example of §14.1.4); Unit or property test | core-1.0 | retained item 120 |

#### 14.1.2 Storage mechanics: locations, atomicity, backup, locking, permissions

Snapshots live in platform-appropriate user state storage, overridable by explicit application configuration (`persistence.path`) or the CLI `--state` flag ([file 07, §8.6.2]) [retained item 121; RAT §8]. An explicit override names the primary snapshot file (not merely a directory); its backup appends `.bak` to that path, while the application lock remains `<app>.lock` in the primary's parent directory.

**Table 14.3 — Default snapshot storage locations**

| Platform | Default directory | Environment override honored |
|---|---|---|
| Linux (and other XDG systems) | `$XDG_STATE_HOME/avui/<app>/` (default `~/.local/state/avui/<app>/`) | `XDG_STATE_HOME` |
| macOS | `~/Library/Application Support/avui/<app>/` | — |
| Windows | `%LOCALAPPDATA%\avui\<app>\` | `LOCALAPPDATA` |

Within the directory, the primary snapshot is `<app>.snapshot.json`; the last-known-good backup is `<app>.snapshot.json.bak`; the lock file is `<app>.lock`. Writes are atomic: the serializer writes to a temporary file in the same directory, flushes and fsyncs it, fsyncs the directory, then renames over the primary — so no reader ever observes a partial file, and a crash mid-write leaves either the old or the new snapshot, never a hybrid. Before a successful rename, the previous primary is copied to the `.bak` last-known-good file; if primary validation (AVUI-SER-005) fails at load, the loader attempts the backup, reports the fallback as a diagnostic, and treats total failure of both as "no snapshot" — defaults plus a first-run, never a startup crash.

Snapshots are bounded in size and write frequency [retained item 120; D-19; SRC-A §23]. A snapshot file carries a configurable size ceiling (default 16 MiB, set via `persistence.max_size_bytes`, minimum 1024 bytes): a serialization exceeding the ceiling is not written — the serializer discards the temporary file, emits a diagnostic naming the serialized size and the ceiling, and leaves the previous primary and `.bak` untouched, so an oversize snapshot degrades persistence rather than corrupting or truncating state. Writes are also frequency-limited: outside the guaranteed write at clean exit, snapshot saves are coalesced trailing-edge with a configurable minimum interval (default 5 s, set via `persistence.write_interval`, minimum 1 s so a misconfigured application cannot fsync-flood the disk); change notifications arriving inside the interval collapse into one write of the latest state. Both knobs are declared in the configuration reference and are inspectable through `doctor`.

Concurrency uses locking and per-instance files. A running instance holds an advisory lock on `<app>.lock` containing its instance ID. A second instance of the same application that cannot acquire the lock does not write to the shared file: it either runs with persistence disabled (`--no-persist` semantics, `persistence.multi_instance: disable`, the default) or writes a per-instance file `<app>.snapshot.<instance-id>.json` (`persistence.multi_instance: per-instance`); two writers never interleave on one file. On platforms supporting POSIX-style permissions, snapshot files are created mode `0600` and state directories mode `0700`; where the platform has no equivalent, the documentation records the gap in the capability profile ([file 10, Schema 11.3]) rather than silently weakening the rule. Secrets are excluded by construction (AVUI-SER-004): nothing in the storage layer ever handles a resolved secret value, so file permissions are defense in depth, not the primary control.

**The `avui.instance/v1` instance-state record.** When the running instance's document enables its local control endpoint (`control.endpoint` under [file 07, §8.6.3]), the instance writes one additional defined artifact beside the lock file: the **`avui.instance/v1` record**, which addresses the endpoint for internal consumers such as `avui reload` ([file 07, §8.6.1]). The record is written atomically (the same temp-file/rename discipline as AVUI-SER-010) when the endpoint is enabled and is removed at clean exit; it has exactly the closed shape

```json
{ "schema": "avui.instance/v1",
  "instanceId": "inst_01JZK4M6T4",
  "pid": 4311,
  "startedAt": "2026-09-03T10:14:03.512Z",
  "endpoint": { "path": "/home/u/.local/state/avui/notes/notes.control.sock" } }
```

A stale record (dead PID, refused connect) is an environment fault reported by the CLI, and `doctor` may report staleness; nothing but the owning instance ever writes or removes its own record. The record is deliberately separate from `<app>.lock` (AVUI-SER-012): the lock is an advisory snapshot-writer lock, and keeping each artifact single-purpose lets an instance run with persistence disabled (`--no-persist`) while still exposing a reload endpoint. A crash-orphaned record is inert — its endpoint is gone — and is reported as stale rather than trusted.

**Table 14.4 — Normative requirements: storage mechanics**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SER-009 | Snapshot storage MUST default to the platform-appropriate user state location of Table 14.3 and MUST be overridable by explicit application configuration and `--state`. | Acceptance scenario run (per-platform path fixtures); CI matrix entry | core-1.0 | retained item 121; [RAT §8] |
| AVUI-SER-010 | Snapshot writes MUST be atomic: temporary file, flush/fsync, rename, directory fsync; a reader MUST never observe a partially written snapshot. | Soak, fuzz, or failure-injection run (kill-during-write corpus) | core-1.0 | retained item 121 |
| AVUI-SER-011 | A last-known-good backup MUST be maintained; on primary validation failure the loader MUST attempt the backup, emit a fallback diagnostic, and treat failure of both as first-run defaults rather than a startup crash. | Soak, fuzz, or failure-injection run (corruption fixtures); Acceptance scenario run | core-1.0 | retained item 121 |
| AVUI-SER-012 | Concurrent instances MUST be serialized by an advisory lock, and a second instance MUST NOT write to a locked shared snapshot file, using either disabled persistence or a per-instance file per declared policy. | Unit or property test (two-instance contention); Acceptance scenario run | core-1.0 | retained item 121 |
| AVUI-SER-013 | Where POSIX-style permissions are supported, snapshot files MUST be created mode `0600` and state directories mode `0700`; platforms without an equivalent MUST record the gap in the capability profile. | CI matrix entry (permission assertions); Specification review | core-1.0 | retained item 121; [RAT §8] |
| AVUI-SER-027 | Snapshot persistence MUST be bounded: a configurable size ceiling (default 16 MiB) MUST refuse oversize writes with a diagnostic while leaving the previous primary and backup intact, and saves outside the clean-exit write MUST be frequency-limited with trailing-edge coalescing under a configurable minimum interval (default 5 s). | Unit or property test (ceiling and coalescing fixtures); Soak, fuzz, or failure-injection run (write-flood run) | core-1.0 | retained item 120; D-19; [SRC-A §23] |

#### 14.1.3 Export: distinct from snapshots

Export is a user-initiated extraction of model data to a file for consumption elsewhere; it shares storage *mechanisms* with snapshots (atomic writes, path policy) but none of their semantics: exports have explicit destinations, are never auto-loaded, and carry no restore behavior [retained item 122].

**Table 14.5 — Export formats and sanitization rules**

| Format | Content form | Sanitization rule |
|---|---|---|
| CSV / TSV | Tabular models; header row; UTF-8 with BOM optional; CSV record layout per RFC 4180 | Formula-injection sanitization: any cell whose text begins with `=`, `+`, `-`, `@`, or leading whitespace followed by one of those characters must be prefixed with a single quote before writing (normative form: AVUI-SER-016). |
| JSON | Single document; model rows as objects | Secret-typed fields excluded; `sensitive` fields redacted per policy. |
| JSONL | One row per line; streaming-friendly for large models | Same per-field rules as JSON; bounded write buffer with backpressure on huge models. |
| Markdown | Pipe table for human review | Cell text escaped for pipe/newline; same secret rules. |
| Text | Fixed-width or delimiter-joined plain rendering | Same secret rules. |

Two scope and execution rules define what an export contains and where it runs [retained item 122; SRC-A §23.8; DS:CMP-134]. Every export names an explicit scope: *export-what-I-see* serializes the visible projection of the model — applied filters, sort order, and column selection as presented on screen — while *export-all* serializes the full underlying model regardless of the current view. The scope is chosen at invocation, never inferred from context, and is recorded in the export's audit record. CSV output is pinned to RFC 4180 record layout (CRLF record separators, RFC 4180 quoting and escaping), with the Table 14.5 sanitization layered on top. Exports execute worker-side on the bounded worker executors of [file 03], streaming with backpressure for large models; an export in flight never blocks the UI writer (single-writer invariant AVUI-RUN-007), and cancellation follows the ordinary command cancellation model.

Three rules make export safe by default. First, formula sanitization (Table 14.5) is non-optional for CSV/TSV, because spreadsheet import is the dominant consumer and formula injection is a known data-exfiltration vector. Second, export writes are atomic (same temp-file/rename discipline as AVUI-SER-010), and overwriting an existing file requires explicit confirmation — an interactive prompt in terminal UI contexts or an explicit `--force`/equivalent flag in scripted contexts; silent overwrite is a defect. Third, every export is an audited operator action: its `data.export` event payload supplies destination path, format, explicit scope, row count, and the invoking identity, and exports initiated through the control plane additionally require the `data.export` grant of [file 10, Table 11.11]. Schema 11.2 deliberately retains no raw payload field: the stored `avui.audit/v1` record carries the invoking identity in its session/client fields and commits to the pre-redaction export payload through `payloadDigest`; it does not retain the destination, format, scope, or row count verbatim. This is the required interpretation of “carrying” for Schema 11.2 and avoids silently widening the audit schema.

**Table 14.6 — Normative requirements: export**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SER-014 | Export MUST be a mechanism distinct from snapshot persistence: explicit invocation, explicit destination, no automatic load or restore semantics. | Specification review; API surface inspection | core-1.0 | retained item 122 |
| AVUI-SER-015 | Table/list models MUST be exportable to CSV, TSV, JSON, JSONL, Markdown, and plain text with the per-format rules of Table 14.5. | Unit or property test (format fixtures); Acceptance scenario run (CLI export) | core-1.0 | retained item 122 |
| AVUI-SER-016 | CSV/TSV export MUST apply formula-injection sanitization per Table 14.5 to every cell. | Unit or property test (injection-pattern corpus); Soak, fuzz, or failure-injection run | core-1.0 | retained item 122; retained item 152 |
| AVUI-SER-017 | Export writes MUST be atomic, and overwriting an existing destination MUST require explicit confirmation or an explicit force flag. | Acceptance scenario run (overwrite-prompt scenario); Unit or property test | core-1.0 | retained item 122 |
| AVUI-SER-018 | Every export MUST produce an operator audit-log record per §14.4.4, and `secret`-typed values MUST NOT appear in exported output. | Acceptance scenario run (audit-correlation scenario); Soak, fuzz, or failure-injection run (redaction sweep) | core-1.0 | retained item 122; [SRC-C N-40]; D-33 |
| AVUI-SER-028 | Export MUST offer an explicit scope choice — export-what-I-see (the visible projection: applied filters, sort order, column selection) or export-all (the full model) — recorded in the export's audit record; export execution MUST run worker-side and MUST NOT block the UI writer; CSV export MUST conform to RFC 4180. | Unit or property test (scope and RFC 4180 fixtures); Acceptance scenario run (worker-side non-blocking export scenario) | core-1.0 | retained item 122; [SRC-A §23.8]; DS:CMP-134 |

#### 14.1.4 Session persistence integration and the save/migrate/restore worked example

The agent/REPL profile of [file 09] persists sessions through the machinery of this chapter: its `avui.session/v1` profile ([file 09, Schema 10.1]) is carried as the single `agent-session` section inside the active application's Schema 14.1 envelope, stored per §14.1.2, classified per Table 14.1, and restored per AVUI-SER-007/008. This chapter adds two integration rules. First, the resumable session ID in `fields.session.id` is stable across restarts and regenerated only on an explicit `session.new`; it is the resume key for the active snapshot. The primary plus last-known-good backup are recovery storage, not a multi-session archive, and this contract defines no separate session-index file or retention-discovery API. Second, enabling transcript-content persistence — off by default per [file 09, Table 10.10] — is itself an audited operator action (§14.4.4), because it changes what leaves volatile memory.

**Worked example: snapshot save/migrate/restore with a stale-ID case.** An operator runs `agent-console` (app version 1.4.2, `avui.session/v1` section version 2). (1) *Declaration*: selecting `application.profile: agent-repl` activates the profile-owned fields of [file 09, Table 10.10]; they are not repeated as generic `persistence.fields`. Widget switches select the sensitive optional fields (`agent-transcript.persist_content`, off by default; `agent-composer.persist_history`, on by default; `agent-composer.persist_draft`, off by default), while `settings.agent_model` supplies the current model/provider default and compatible non-secret parameter map. (2) *Save*: at clean exit, the serializer captures the profile fields, resolving the active View and split panes to stable IDs (`main`, `tools`, `metrics-panel`); `composer.history` passes the redaction filter, which excludes one entry matching an API-key pattern; the envelope is written atomically with mode 0600; the previous file becomes `.bak`; a `snapshot.capture` audit record is written. (3) *Upgrade*: the operator installs app version 1.5.0, whose session section is version 3 (adds `viewport: {"anchor_block": null, "following": true}` when absent) and whose configuration renames split widget `metrics-panel` to `metrics-table`. (4) *Restore*: the loader validates the digest, applies the registered `v2 → v3` migration, and re-validates. Phase one seeds builder values; phase two applies split weights to mounted stable IDs. The persisted split entry for `metrics-panel` no longer resolves: per AVUI-SER-008 it is ignored, a diagnostic `stale snapshot id 'metrics-panel' in section 'agent-session'` is emitted, the stale count visible in `inspect` becomes 1, and the new `metrics-table` receives its declared defaults. The transcript restores metadata-only because content persistence is off, marked "content unavailable" rather than fabricated (AVUI-AGT-020). Observable outcomes: first presented frame already shows restored layout; one stale-ID diagnostic; zero restore errors; the on-disk file remains at version 2 until the next save rewrites it at version 3.

**Table 14.7 — Normative requirements: session persistence integration**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SER-019 | Agent/REPL session persistence MUST carry the `avui.session/v1` profile as a section of the Schema 14.1 envelope and MUST use the storage, atomicity, backup, and permission mechanics of §14.1.2. | Schema validation test; Acceptance scenario run (save/migrate/restore worked example) | staged-1.0 | [SRC-C N-15]; D-19; retained item 120 |
| AVUI-SER-020 | Resumable session IDs MUST be stable across restarts and regenerated only on explicit `session.new`; enabling transcript-content persistence MUST be recorded in the operator audit log. | Acceptance scenario run (resume matrix); Unit or property test | staged-1.0 | [SRC-C N-15]; [SRC-C N-40]; D-33 |

### 14.2 Record and Replay

#### 14.2.1 Application recording and deterministic replay

Recording makes any rendering or interaction bug shippable as a file that reproduces it exactly, without the reporter's data sources, network, or machine [SRC-C N-35; DS:CFG-040]. The recording envelope (`avui.record/v1`) is a single canonical JSON document — UTF-8, sorted object keys, no insignificant whitespace, finite numbers only — whose display stream is the canonical `avui.display/v1` documents produced per frame; there is no binary segment, framing, or chunking in v1, and framing is deferred to a future major revision (`avui.record/v2`) per the versioning policy of [file 07, §8.1.4]. The envelope captures five streams, because determinism requires replaying *every* input a frame ever consumed [SRC-C C-11]:

1. **Input events** — the normalized events of [file 04] (key, paste, mouse, resize, focus) with their sequence positions.
2. **Provider samples** — provider output envelopes ([file 06]) as delivered to bindings, so replay needs no live sources.
3. **Capabilities** — the resolved terminal/backend capability set and the implementation capability profile ([file 10, Schema 11.3]), because style resolution and rendering are capability-dependent.
4. **Clock** — the virtual tick values delivered by the scheduler; replay runs on the fake clock of [file 03, §4.4] and feeds exactly these values, which is why scheduling itself uses monotonic virtual time (AVUI-RUN-037).
5. **Display-list stream** — the backend-neutral display lists produced per frame, recorded as the expected output.

The header records implementation name/version, a digest of the (redaction-normalized) configuration, the application identity, the recording schema version, clock epoch metadata, and an optional `determinism` object (`{"wall_clock_observed": boolean}`, set when the recorded run consumed a wall-clock source the implementation can observe; implementations that cannot observe the consumption do not set the flag and do not claim the guarantee). Apart from that object, the header's closed key set (`implementation`, `configuration_digest`, `application`, `clock`) is unchanged. The envelope carries one optional top-level member, `reconstruction`, adjacent to `header` (below); the integrity digest is computed over the whole canonical document with `integrity.digest` zeroed, so it covers `reconstruction` automatically, and recordings without a `reconstruction` member decode and replay exactly as before (stored-frame verification). Readers reject unknown envelope members with a structured error rather than skipping them, so a reader of the current generation that has not been updated cannot consume a reconstructable recording — this is a bounded, stable-error incompatibility resolved by shipping the updated codec in the same release in both realizations (AVUI-TEST-035). Replay runs against the headless deterministic runtime ([file 03, §4.1]): recorded inputs are fed at recorded sequence positions, recorded clock values drive the scheduler, recorded provider samples are delivered through the normal provider-envelope path, and the resulting display lists are diffed frame-by-frame against the recorded stream. Because rendering is a pure function of a fixed frame input (AVUI-RUN-002), a correct runtime reproduces the recorded display lists exactly; any divergence is a conformance failure attributable to a specific frame. Recording files contain no recoverable secrets: the same redaction filters as snapshots (AVUI-SER-004) run on every stream before write, and a recording that would capture a `secret`-classified value records a redaction marker instead. Recording is bounded: a size ceiling (default 256 MiB) finalizes the file cleanly with a truncation marker rather than corrupting it. The CLI surface (`avui record`/`avui replay`, `--record`/`--replay`, machine-readable metadata) is owned by [file 07, §8.6.1]; this chapter owns the format and mechanics.

**Self-contained reconstruction (ADR-0003).** Feeding recorded inputs and samples through a runtime only reproduces display lists if the runtime is running *the same application*, and a configuration digest is not an application definition. Reconstruction is therefore defined per application class [file 03, §4.1; SRC-A §9.5]:

- **Declarative applications** — *reconstruction* means: replay builds the application through the ordinary declarative loader (the full ten-stage pipeline of [file 07, §8.5.1], including stage-10 construction proving, AVUI-CFG-028) from the **canonical redacted normalized `avui.app/v1` document embedded in the recording**, mounts it on the headless deterministic runtime with the recorded capability profile, feeds the merged recorded streams through the ordinary runtime queue and scheduler, and diffs each *newly produced* display list against the recorded display stream.
- **Embedded/library applications** — a recording made from an application built through the library API has no document, and the contract does not invent one. Such recordings carry `reconstruction.kind: "none"` and support exactly two replay forms: stored-frame verification (below) and factory-supplied reconstruction via the library API, where the *replier* supplies an in-process application factory. The factory is code on the replier's machine, never content in the file; the CLI never has a factory, so CLI replay of a `kind: "none"` recording is always stored-frame mode and its metadata reports `reconstructable: false`. A recorder for an embedded application MUST set `kind: "none"` and MUST NOT claim reconstructability (capability truth).

Stored-frame verification remains a first-class mode for declarative recordings too: each recorded `avui.display/v1` frame is validated and re-rendered through the real headless backend transaction path and compared to its stored snapshot. It is the fallback whenever reconstruction is unavailable or refused, and it is the mode that existing fixtures and truncated recordings keep passing.

The `reconstruction` member has a closed field set; readers reject unknown members with a structured error. `kind` is `declarative` or `none` (`none` recordings omit `document` and carry exactly `{"kind": "none"}`). `schema` names the embedded document's schema identifier — for 1.0 always `avui.app/v1` (AVUI-CFG-012 governs future revisions); a recording whose embedded schema the reader does not support is `reconstruction-unavailable`. `document` is the exact canonical JSON serialization of the normalized application document as the loader produced it at record time, after the redaction filter: it is the document that `header.configuration_digest` commits to, and implementations MUST satisfy `configuration_digest == sha256(canonical_json(document))` whenever `kind` is `declarative`, making the digest a verifiable binding rather than decorative metadata. `redacted` is true when the redaction filter altered the document — the reconstructed application then differs from the origin (a redacted credential field shows its placeholder), but the recorded frames were themselves rendered from redacted material at record time, so verification equality is unaffected; only interpretability of the reconstructed view state is reduced, and the replay metadata reports `redacted: true`. `persistence_seed_applied` is true when a snapshot seed was loaded before the first recorded frame; replay never loads snapshots, so a seeded session is only partially reproducible and the flag makes that visible instead of silent. A configuration that cannot be redacted into a schema-valid document (for example a secret-classified structural value) makes the recording non-reconstructable: the recorder emits `kind: "none"`, marks `redaction.applied`, and continues capturing streams — recording is never failed by redaction. The document is embedded once, at recorder construction, from the already-validated normalized document (the recorder exists only after the full pipeline has accepted it — no unvalidated execution path, AVUI-CLI-002), and is immutable for the life of the recording.

Reconstruction is offline by construction: it consumes the embedded document and the recorded streams only and MUST NOT resolve package imports from disk or network, contact secret providers, read snapshots, or perform ambient discovery of any kind. Replay execution inherits the deterministic-runtime disciplines: input events, provider samples, capability entries, and clock ticks carry positions in the one shared application sequence domain of [file 03, §4.5] and are merged on their recorded positions into the ordinary runtime queue (recorded positions establish relative order; the replay host renumbers into its own sequence domain); the scheduler runs on the fake clock of [file 03, §4.4], advancing exactly to the recorded tick values and never on wall time; streams may legitimately end at different lengths, and entries with no consuming frame are harmless; any malformed, unknown, out-of-order, or digest-mismatching element rejects the entire recording with a stable structured error naming the offending stream and position (whole-file rejection — replay never partially trusts a recording). Replay runs with persistence fully disabled: no snapshot load or write, no state directory, no lock, no audit writes — replay's only output is its report (and terminal bytes in interactive mode). Command providers and external effects never execute during replay: command providers do not start, and their contributions come from the recorded provider stream; the protocol-level opt-in of §14.2.2 is scoped to the file 10 control operations only. When the recorded run consumed a nondeterministic source the implementation can observe, the recorder sets `header.determinism: {"wall_clock_observed": true}`; such recordings replay honestly but may diverge at frames whose content depended on the source, and the metadata retains the flag — an implementation that cannot observe the consumption does not set the flag and does not claim the guarantee.

Replay modes and trust posture. Two replay modes exist: *verification replay* (default; asserts display-list equality and reports the first divergent frame) and *interactive replay* (scrubs through recorded frames on a live terminal for human inspection; produces no conformance verdict). A mode *selector* selects the verification strategy: `auto` (default — reconstruct when the recording carries a usable `reconstruction` section and the reader supports its embedded schema, else stored-frame), `stored` (always stored-frame), and `reconstruct` (require reconstruction; a recording that cannot support it is a content failure). Because reconstruction *executes* the embedded document, replay inherits the `run` trust rules of [file 07, §8.4.3] / AVUI-CFG-026 for untrusted input: the embedded document starts at the `restricted` profile / inspect-only tooling stance; elevating to the document's declared profile requires an explicit, attributable `--trust` grant on the replay invocation, and the executable-artifact classification is displayed before execution exactly as for `run`. The recording's own header trust data is never a grant. A recording MUST NOT contain, and reconstruction MUST NOT load or execute: plugins or registry factories, custom serializers, custom YAML tags beyond the closed `!append` set, command/process executions, network access, or secret-provider resolution — the reconstructed application is built from built-in registries only, a document that would require anything external fails construction under the restricted posture and yields `reconstruction-unavailable` (never a silent weakening), and the prohibition is enforced at reconstruction start, not merely at record time.

Verification replay has the following closed outcome set (`mode` is the selected strategy; `reason` is a stable machine-readable code riding the common structured-error contract of [file 14, §15.1]; exit codes follow [file 07, AVUI-CLI-003]):

| Condition | Outcome | `ok` | Exit code |
|---|---|---|---|
| Reconstructed replay, all frames match | `verified` (full AVUI-SER-023 verification) | true | 0 |
| Reconstructed replay, frame N diverges | `diverged`, `first_divergent_frame: N` | false | 1 |
| Stored-frame verification passes | `verified-stored` (reported as not a full AVUI-SER-023 verification) | true | 0 |
| Stored-frame verification, frame N mismatches | `diverged-stored`, names N | false | 1 |
| Mode `reconstruct`, recording is `kind: "none"` or schema unsupported | `reconstruction-unavailable` | false | 1 |
| Embedded document fails any validation/construction stage under the replay posture | `reconstruction-unavailable` with the loader's structured diagnostics (bounded) | false | 1 |
| Recording malformed / digest mismatch / unknown member | `invalid-recording` (stable structured error, whole-file rejection) | false | 1 |
| Recording unreadable (I/O) | usage/environment fault | false | 2 |
| `--replay-mode` unknown, positional/flag mixing, document argument given | usage error (AVUI-CLI-003) | false | 2 |

Failure reasons ride the common structured-error contract: stable codes, bounded sanitized context, no arbitrary exception text in reports.

#### 14.2.2 Protocol-traffic recording and replay

External-agent sessions (MCP/AHP) are recordable and replayable as the file 10 mechanism (N-60) realized here [RAT §4]. File 10 owns *what is captured* — the ordered envelope stream, AHP snapshots and ordered actions, approval requests and decisions, reconciliation outcomes ([file 10, §11.8.2]) — and the semantic equivalence a replay must demonstrate. This chapter owns the storage: protocol recordings are a `protocol` section inside the `avui.record/v1` envelope (one per agent session, keyed by session ID), sharing the header, retention, and the redaction pipeline of §14.2.1 — recorded traffic passes the same filters as audit records ([file 10, Schema 11.2]) before write, and `payloadDigest` values let a reviewer verify that replay consumed the same logical inputs without retaining the inputs themselves. Replay guarantees, restated as storage-level obligations: ordering is preserved exactly (sequence numbers, not re-timing); approvals resolve from the recording rather than prompting; and destructive side effects (`command.invoke` for provider-exposed commands, `input.inject`, `fs.write`-backed operations, `snapshot.restore`, `lifecycle.control`, `config.reload`) replay as verified stubs whose recorded results are asserted against the catalog result schemas, with live re-execution only behind an explicit opt-in flag recorded in the replay metadata.

**Table 14.8 — Normative requirements: record and replay**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-SER-021 | Recording MUST capture input events, provider samples, resolved capabilities, clock tick values, and the display-list stream in one `avui.record/v1` envelope with a metadata header (implementation, configuration digest, application identity, schema version). | Schema validation test; Acceptance scenario run (record/replay CLI scenarios) | staged-1.0 | [SRC-C N-35]; DS:CFG-040 |
| AVUI-SER-022 | Recording MUST apply the §14.1.1 redaction filters to every captured stream before write; a recording MUST NOT contain recoverable secrets, and redacted captures MUST be marked. | Soak, fuzz, or failure-injection run (secret-injection corpus against recordings) | staged-1.0 | [SRC-C N-35]; [SRC-C N-38]; D-33 |
| AVUI-SER-023 | Verification replay on the headless deterministic runtime MUST feed recorded inputs, provider samples, and clock values at recorded sequence positions and MUST reproduce the recorded display lists exactly (rendering determinism per AVUI-RUN-002); any divergence MUST be reported as a conformance failure naming the first divergent frame. A reconstruction-based replay satisfying this clause is a full verification; when reconstruction is unavailable or refused, stored-frame verification (§14.2.1) is the defined fallback outcome and is reported as such — never presented as a full verification. | Headless golden display-list test (replay corpus); Acceptance scenario run | staged-1.0 | [SRC-C N-35]; [SRC-C C-11] |
| AVUI-SER-024 | Recordings MUST be size-bounded with a default ceiling, and reaching the ceiling MUST finalize the file cleanly with a truncation marker; record and replay metadata MUST be available in `--format json`. | Unit or property test (ceiling fixtures); Acceptance scenario run (CLI metadata) | staged-1.0 | [SRC-C N-35]; [RAT §9] |
| AVUI-SER-025 | Protocol-traffic recording MUST store the capture set of [file 10, §11.8.2] as a per-session `protocol` section of the recording envelope, MUST share the redaction pipeline of §14.2.1, and MUST preserve `payloadDigest` integrity commitments. | Protocol conformance test (record/replay corpus); Schema validation test | optional-capability | [SRC-C N-60]; [RAT §4] |
| AVUI-SER-026 | Protocol replay MUST preserve ordering exactly, MUST resolve approvals from the recording without prompting, and MUST replay destructive side effects as verified stubs by default, with live re-execution only behind an explicit opt-in flag recorded in the replay metadata. | Protocol conformance test (replay-stub corpus); Acceptance scenario run | optional-capability | [SRC-C N-60]; D-33 |
| AVUI-SER-029 | A recording of a declarative application MUST embed the canonical redacted normalized application document bound by the configuration digest (§14.2.1), and verification replay MUST reconstruct the application through the ordinary loader and reproduce recorded display lists from newly produced frames, or report a defined non-reconstructable outcome (`reconstruction-unavailable` / stored-frame fallback). Reconstruction MUST be offline (no package resolution, secret providers, snapshots, or ambient discovery) and MUST NOT load or execute plugins, custom serializers, custom YAML tags beyond the closed `!append` set, command/process executions, network access, or secret-provider resolution. | Headless golden display-list test (replay corpus); Schema validation test | staged-1.0 | [SRC-C N-35]; DS:CFG-040 |

### 14.3 Plugins, Registries, and Dependency Injection

#### 14.3.1 Typed registries and the registry entry schema

All extensibility in AVUI flows through typed registries: named factories plus metadata, one registry per extension kind [retained item 131]. Nine registry kinds are normative: widgets, providers, commands/actions, transforms, themes, backends, serializers, config extensions (custom sections and YAML tags beyond the closed set of [file 07]), and dev tools (inspector panes, doctor checks). Every registered entry conforms to one schema:

**Table 14.9 — Registry entry schema (all nine registry kinds)**

| Field | Type | Required | Contract |
|---|---|---|---|
| `name` | namespaced string | yes | Stable registered name (for example `provider:http-json`), unique within its registry per Application; independent of implementation class names so implementations can refactor freely (retained item 112). |
| `factory` | callable/constructor reference | yes | In-code reference; never serialized and never spelled in declarative documents (AVUI-CFG-011's no-serialized-callables rule, [file 07, §8.2.3]). |
| `schema` | JSON Schema | yes | Validates the entry's declarative configuration fragment at stage 5 (structural/schema validation) of the validation pipeline of [file 07, §8.5.1, Table 8.8]; entries with no configuration register the empty schema. |
| `version` | SemVer string | yes | Version of the entry itself, surfaced in diagnostics, `doctor`, and the SBOM (§14.3.4). |
| `capabilities` | string set | yes (may be empty) | Declared capability requirements (for example `network.http`, `process.execute`); checked against the active trust stance before instantiation ([file 14]). |
| `origin` | object | yes | Supply-chain metadata: `{package, publisher, path-or-uri, hash?}`; `hash` optional per N-39; recorded so duplicate/override diagnostics can name where an entry came from. |
| `framework` | SemVer range | yes | Compatible framework version range; checked at load per §14.3.3. |
| `kind` | registry kind | yes | One of the nine kinds; an entry registered under the wrong kind is a registration error. |

Declarative documents reference registered names only (`provider:http-json`, `widget:sparkline`); the loader resolves names through the registries, and an unresolvable name is a validation error with source location, never an attempted import.

Registered names follow a reverse-domain namespace convention so third parties can publish extensions without a central name authority. Framework built-ins use short names within the kind namespace (`provider:http-json`, `widget:sparkline`, origin `avui-core`); third-party entries qualify the name segment in reverse-domain form (`widget:com.acme.sparkline`, `provider:org.example.http-json`), complementing the `x-` reverse-domain extension-key convention for configuration keys of [file 07, §8.2.4] (AVUI-CFG-015). Collisions between unrelated vendors are then structurally impossible: registries still enforce uniqueness per Application (§14.3.2), but the convention rather than the registry is what keeps names from different publishers disjoint. Registries accept any unique name — they do not enforce the convention, because legitimate single-vendor applications may use short names of their own — while `doctor` lints non-conforming third-party names as warnings so packaging mistakes surface early.

**Table 14.10 — Normative requirements: registries**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-001 | The implementation MUST provide typed registries for the nine kinds — widgets, providers, commands/actions, transforms, themes, backends, serializers, config extensions, and dev tools — each conforming to Table 14.9. | API surface inspection; Schema validation test | core-1.0 | retained item 131 |
| AVUI-PLG-002 | Registered names MUST be stable, namespaced, and independent of implementation class names; declarative documents MUST reference entries only by registered name, with unresolvable names producing validation errors carrying source locations. | Schema validation test; Unit or property test (resolution fixtures) | core-1.0 | retained item 131; retained item 112; retained item 114 |
| AVUI-PLG-003 | Factory references MUST NOT be serializable, and declarative documents MUST NOT spell implementation class or module paths. | Schema validation test (malicious-name corpus); Specification review | core-1.0 | retained item 115; retained item 131; retained item 152 |
| AVUI-PLG-004 | Every registry entry MUST declare its capability requirements, which MUST be checked against the active trust stance before instantiation. | Acceptance scenario run (denied-capability plugin scenario); Specification review | core-1.0 | retained item 131; C-12; D-20 |

#### 14.3.2 Registration rules: duplicates and overrides

Registration is explicit and fail-fast. Registering a name already present in a registry fails with an error naming both the existing entry's origin and the new entry's origin, unless the caller passes an explicit override flag [retained item 132]. An override is never silent: it emits a diagnostic identifying the replaced entry (name, version, origin) and the replacing entry, and it is recorded in the operator audit log when it occurs at runtime under the standalone runner. Built-in framework entries are ordinary registry occupants — they are registered at Application construction with origin `avui-core` — so applications can deliberately replace a built-in provider or theme through the same override path, with the same diagnostics. All plugin registration, validation, and compatibility checking completes before the backend enters raw/alternate-screen mode (§14.3.3), so a registration failure is reported on a pristine terminal.

**Table 14.11 — Normative requirements: registration rules**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-005 | Duplicate registration of an already-registered name MUST fail with an error naming both origins, unless the caller passes an explicit override flag. | Unit or property test (duplicate/override matrix) | core-1.0 | retained item 132 |
| AVUI-PLG-006 | An override MUST emit a diagnostic identifying the replaced and replacing entries (name, version, origin), and runtime overrides under the standalone runner MUST be recorded in the operator audit log. | Unit or property test; Acceptance scenario run (audit correlation) | core-1.0 | retained item 132; [SRC-C N-40] |
| AVUI-PLG-007 | Registration, validation, and compatibility failures MUST be detected and reported before the backend enters raw/alternate-screen mode. | Pseudo-terminal test with a VT parser (failure-before-mode-entry) | core-1.0 | retained item 134; retained item 145 |

#### 14.3.3 Controlled discovery and lifecycle hooks

Discovery is controlled, never ambient [retained item 133]. Plugins load only from configured roots — the `--plugin-path` directories of [file 07, §8.6.2] or application-declared roots — filtered by an allowlist of plugin names or origins; there is no scan of ambient search paths, and world-writable plugin directories are rejected with a `doctor`-visible diagnostic ([file 14] owns the path policy). A hardened mode (selected per application or per profile) disables auto-discovery entirely: only programmatically registered entries and explicitly enumerated plugin files load. Declarative documents can never trigger module import: a configuration names registered types (AVUI-PLG-002/003), so "YAML caused code to load" is impossible by construction rather than by filter.

Plugins participate in the application lifecycle through hooks scoped to the Application — not process-global — so coexisting Applications (AVUI-RUN-005) run independent plugin lifecycles [retained item 134].

**Table 14.12 — Plugin lifecycle hooks (application-scoped, in order)**

| Hook | When invoked | Contract on failure |
|---|---|---|
| `on_register` | Entry added to a registry | Registration rejected; error names plugin origin. |
| `on_validate` | Configuration validated against the entry's schema | Accumulated as a validation error with source location. |
| `on_compat_check` | Framework-range check, before terminal mode | Load refused with diagnostic; terminal untouched (AVUI-PLG-007). |
| `on_app_start` | Application enters startup, after tree construction | Failure disables the plugin, emits a diagnostic; the application continues without it unless the plugin was declared required. |
| `on_reload` | Theme/style hot reload or validated `reload` command ([file 07]) | Reload rejected for that plugin's contributions; prior state retained. |
| `on_app_stop` | Application shutdown, inside the graceful-shutdown budget of [file 03, §4.3.3] | Logged; shutdown continues; hook runs under the shutdown deadline. |

Version-range compatibility is checked at `on_compat_check`: an entry whose declared `framework` range excludes the running version is refused before any of its factories run, with a diagnostic naming the entry, its range, and the running version.

**Table 14.13 — Normative requirements: discovery and lifecycle**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-008 | Plugin discovery MUST occur only from configured roots filtered by an allowlist; ambient search-path scanning MUST NOT occur, and world-writable plugin directories MUST be rejected with a diagnostic. | Acceptance scenario run (discovery fixtures); Specification review | core-1.0 | retained item 133; retained item 152 |
| AVUI-PLG-009 | A hardened mode MUST be available that disables auto-discovery entirely, loading only programmatically registered entries and explicitly enumerated plugin files. | Acceptance scenario run (hardened-mode scenario); API surface inspection | core-1.0 | retained item 133; D-20 |
| AVUI-PLG-010 | Loading a declarative document MUST NOT trigger module import; configuration references MUST resolve only through registry names. | Schema validation test (import-attempt corpus); Soak, fuzz, or failure-injection run | core-1.0 | retained item 133; retained item 115; retained item 152 |
| AVUI-PLG-011 | Plugins MUST receive the application-scoped lifecycle hooks of Table 14.12 with the stated failure semantics; hooks MUST NOT be process-global (coexisting Applications per AVUI-RUN-005). | Unit or property test (hook-order and isolation fixtures) | core-1.0 | retained item 134 |
| AVUI-PLG-012 | A plugin's declared framework version range MUST be checked at load, before terminal mode entry, and an incompatible plugin MUST be refused with a diagnostic naming entry, range, and running version. | Unit or property test (range fixtures); Pseudo-terminal test with a VT parser | core-1.0 | retained item 134 |

#### 14.3.4 Plugin trust and supply-chain metadata

The trust model is deliberately plain: in-process plugins are *trusted code*, executing with the full authority of the application, exactly like application code itself [retained item 135; SRC-A §29.1]. AVUI is a UI framework, not a sandbox; the controls for plugins are therefore front-loaded — discovery allowlists, hardened mode, declared capabilities checked against the trust stance, and version-range gating — rather than runtime confinement, and the documentation states this explicitly so no user mistakes a registry for a security boundary. An external (out-of-process) plugin protocol is a possible future boundary and is preserved as a design constraint: registry entries already carry origin and capability metadata sufficient to route a factory through the framed envelope and `avui-host` machinery of [file 03, §4.2.6], so a future isolated-plugin capability needs no registry schema change. Its specification is deferred.

Supply-chain metadata makes trust auditable [SRC-C N-39]: every plugin and package records origin (package, publisher, path-or-URI) and version; content hashes are optional; signature verification is optional and explicitly *outside core* — a deployment that needs it composes an external verifier that gates the allowlist, rather than the framework growing a PKI. Released AVUI binaries and binding packages are published with a software bill of materials (SBOM) enumerating their dependencies, so downstream consumers can answer "what is inside this artifact" without reverse engineering.

**Table 14.14 — Normative requirements: plugin trust and supply chain**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-013 | In-process plugins MUST be documented as trusted code executing with full application authority, and loading one MUST require an explicit trust decision under the standalone runner. | Specification review; Acceptance scenario run (trust-gated load) | core-1.0 | retained item 135; C-12; D-20 |
| AVUI-PLG-014 | Registry entry metadata MUST be sufficient to route factories through an out-of-process boundary; specification of an external plugin protocol itself is deferred. | Complexity or resource-bound analysis; Specification review | deferred | retained item 135; D-08 |
| AVUI-PLG-015 | Every plugin/package MUST record supply-chain metadata — origin, version, optional content hash — surfaced in `doctor` and inspection output; signature verification MUST remain optional and outside core. | Acceptance scenario run (doctor output); API surface inspection | core-1.0 | [SRC-C N-39]; retained item 135 |
| AVUI-PLG-016 | Released AVUI binaries and binding packages MUST be published with an SBOM enumerating their dependencies. | Delivery-pipeline inspection; Packaging/install test in CI | core-1.0 | [SRC-C N-39] |

#### 14.3.5 Dependency injection: services, scopes, disposal, cycles

The framework's own dependencies are injectable services, not hard-wired singletons [retained item 136]: clock, diagnostics sink, scheduler, worker executors, filesystem, HTTP client, secrets provider, and application-defined services. This is what makes headless determinism (fake clock, virtual filesystem), redaction testing (recording diagnostics sink), and offline conformance (stub HTTP) possible without monkey-patching; every injectable service has a documented test-double interface [retained item 136]. Services resolve from a container with five scopes:

**Table 14.15 — Dependency-injection scopes**

| Scope | Lifetime | Typical occupants |
|---|---|---|
| `process` | Host process; shared across Applications where the host opts in | Process-wide log sinks, shared worker pools |
| `application` | One Application instance | Clock, scheduler, diagnostics, secrets provider, HTTP, filesystem defaults |
| `view` | One View mount | View-local caches, per-view provider supervisors |
| `widget` | One widget instance | Per-widget transform state |
| `command` | One command invocation | Per-invocation context: arguments, cancellation token, trace ID |

Two invariants keep the container predictable. Disposal is deterministic: when a scope ends, its services are disposed in exact reverse order of construction, so a service can rely on its dependencies still being alive during its own teardown; scope teardown participates in the aggregated cleanup of [file 03, §4.3.3]. Cycles are construction errors: the container builds a dependency graph at resolution time, and a cycle fails with an error naming the full cycle path (for example `scheduler → diagnostics → clock → scheduler`), never a deadlock or a partially constructed service.

**Table 14.16 — Normative requirements: dependency injection**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-017 | Clock, diagnostics, scheduler, workers, filesystem, HTTP, secrets, and application services MUST be injectable; framework code MUST NOT hard-wire singletons for them (per-Application service instances per AVUI-RUN-005). | API surface inspection; Unit or property test (injection fixtures) | core-1.0 | retained item 136 |
| AVUI-PLG-018 | Every injectable service MUST be replaceable by a documented test double without monkey-patching, and the headless harness MUST use injected fakes for clock and filesystem. | Headless golden display-list test (fake-clock conformance); API surface inspection | core-1.0 | retained item 136; DS:TEST-010 |
| AVUI-PLG-019 | The container MUST implement the five scopes of Table 14.15, with service lifetimes bounded by their scope. | Unit or property test (scope-lifetime fixtures) | core-1.0 | retained item 137 |
| AVUI-PLG-020 | Scope teardown MUST dispose services in exact reverse order of construction, deterministically. | Unit or property test (disposal-order fixtures) | core-1.0 | retained item 137 |
| AVUI-PLG-021 | Dependency cycles MUST be detected at resolution time and MUST fail with an error naming the full cycle path. | Unit or property test (cycle fixtures) | core-1.0 | retained item 137 |

#### 14.3.6 Public API classification, versioning, and the exception hierarchy

The public surface is classified so consumers can rely on it rationally [retained item 138]:

**Table 14.17 — Public API classification**

| Class | Stability | Rules |
|---|---|---|
| `stable` | SemVer-guaranteed | Breaking changes only at a major version; deprecations follow the targeted-deprecation policy below. |
| `provisional` | Evolving | May change at a minor version with explicit changelog notice; promoted to `stable` or withdrawn; never silently reclassified. |
| `internal` | No guarantee | Not part of the curated import surface; reachable only through explicitly internal namespaces; use is at the consumer's risk and detectable by lint. |

Each language realization publishes a *curated import surface*: the documented set of modules/namespaces through which `stable` and `provisional` APIs are reached ([file 11], [file 12]). Versioning is semantic across the specification, the C++ library, and the Python package, and deprecations are targeted: a deprecated API carries a machine-readable deprecation code, a migration note, and a removal no earlier than the next major version; requirement IDs themselves follow the tombstoning rules of [file 00, §1.1.3].

Errors are structured, not stringly [retained item 139]. One exception/error hierarchy roots at a common base (`AvuiError` / `avui::Error`) carrying: a stable machine-readable `code` (for example `AVL-CONFIG-CYCLE`, `AVP-PROVIDER-TIMEOUT`), a `category` aligned with the error-scope taxonomy of [file 14, §15.1.1], structured `context` (object identity, stable IDs, source locations), `source` provenance (which subsystem, plugin origin, or configuration location raised it), a `retry_safe` flag stating whether re-invocation is side-effect-safe, and a `remediation` hint written for operators. Errors raised by plugins are wrapped — not replaced — with plugin origin provenance attached, so a failure inside third-party code is attributable. The error *context schema*, sanitization rules, and boundary policies are owned by [file 14, §15.1]; this chapter owns the hierarchy and its surface contract.

**Table 14.18 — Normative requirements: API classification and errors**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-022 | Public APIs MUST be classified as stable/provisional/internal per Table 14.17, and each realization MUST publish a curated import surface exposing only stable and provisional APIs. | API surface inspection | core-1.0 | retained item 138 |
| AVUI-PLG-023 | The error hierarchy MUST root at a common base carrying code, category, context, source provenance, retry-safety flag, and remediation hint. | API surface inspection; Unit or property test (error-fixture corpus) | core-1.0 | retained item 139 |
| AVUI-PLG-024 | Errors raised by plugins MUST be wrapped with plugin origin provenance attached, never replaced. | Unit or property test; Soak, fuzz, or failure-injection run | core-1.0 | retained item 139; retained item 132 |
| AVUI-PLG-025 | Retry-safety flags MUST be truthful: a command or operation marked `retry_safe` MUST be idempotent under re-invocation. | Unit or property test (retry fixtures); Conformance parity suite | core-1.0 | retained item 139 |
| AVUI-MAINT-001 | The specification, the C++ library, and the Python package MUST use semantic versioning, with breaking public-API changes confined to major versions. | Delivery-pipeline inspection; Specification review | core-1.0 | retained item 138 |
| AVUI-MAINT-002 | Deprecations MUST be targeted: machine-readable deprecation code, migration note, and removal no earlier than the next major version; requirement IDs MUST follow the tombstoning rules of [file 00, §1.1.3]. | Specification review; Traceability-matrix audit | core-1.0 | retained item 138; [SRC-B §0.3] |

#### 14.3.7 Stdio discipline

A terminal UI owns its terminal; stray bytes on stdout/stderr corrupt the frame, desynchronize damage tracking, and break the single-writer invariant (AVUI-RUN-007) [retained item 140]. The discipline is threefold. First, while a backend is in raw/alternate-screen mode, framework code never writes to stdout/stderr, and neither framework code nor the shipped examples call `logging.basicConfig()` (Python) or an equivalent global console-handler installation; diagnostics flow to the injected diagnostics sink (AVUI-PLG-017), whose default target is a file or an in-memory ring, never the terminal. Second, the framework provides stdio capture: an opt-in guard that intercepts writes to the process stdout/stderr while the backend owns the screen, attributes each write to its source (stack attribution in debug builds), and routes it to the diagnostics sink with a `stdio.write` event. Third, a strict-stdio development mode escalates any such stray write to an error, so application and plugin authors find their leaks in development rather than in bug reports. During suspension and external-process interaction ([file 03]), the backend yields the terminal first, so legitimate child-process output has a defined window and the discipline applies exactly when the framework owns the screen.

**Table 14.19 — Normative requirements: stdio discipline**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PLG-026 | While a backend owns the terminal in raw/alternate-screen mode, framework code MUST NOT write to stdout/stderr and MUST NOT install global console logging handlers (`logging.basicConfig()` or equivalent); diagnostics MUST flow to the injected diagnostics sink (single-writer invariant AVUI-RUN-007). | Pseudo-terminal test with a VT parser (clean-frame corpus); Specification review | core-1.0 | retained item 140 |
| AVUI-PLG-027 | An opt-in stdio capture guard MUST intercept stray stdout/stderr writes while the backend owns the screen, attribute them to their source, and route them to the diagnostics sink. | Unit or property test; Pseudo-terminal test with a VT parser | core-1.0 | retained item 140 |
| AVUI-PLG-028 | A strict-stdio development mode MUST be available that escalates any stray write to an error. | Acceptance scenario run (dev-mode scenario); Unit or property test | core-1.0 | retained item 140 |

### 14.4 Observability and Developer Tooling

#### 14.4.1 The observability signal matrix

AVUI is infrastructure used to build other applications; framework behavior must be inspectable without attaching a debugger for routine failures [retained item 146; SRC-A §28.1]. Observability is one bounded pipeline — signals originate in the runtime, flow to the injected diagnostics sink, and are projected onto the surfaces below — so the inspector, the CLI, and crash reports all read the same data. Every buffer in this pipeline is bounded and every high-frequency signal is samplable; observability itself respects the bounded-everything principle and is disableable with near-zero overhead.

**Table 14.20 — Observability signal matrix**

| Signal | Content | Bound / sampling | Primary surface |
|---|---|---|---|
| Structured logs | Named loggers `avui.lifecycle`, `avui.input`, `avui.event`, `avui.command`, `avui.focus`, `avui.layout`, `avui.render`, `avui.backend`, `avui.provider`, `avui.binding`, `avui.config`, `avui.persistence`, `avui.plugin`, `avui.performance`; structured fields, never free-text-only | Bounded ring per logger (default 4,096 entries); per-category levels; high-frequency categories (`render`, `input`) support sampling | Diagnostics sink → file, overlay, `inspect` |
| Metrics | Queue depth and maximum; events by type; dropped/coalesced messages; frame count and duration distribution; style/layout/paint/diff/commit stage durations; changed cells and full-frame count; invalidations by class/source; provider latency, errors, stale duration, retries; command duration and failures; task count and cancellation latency; widget count, mounted depth, virtualized item count; configuration reload count by outcome and by delta classification (`live-safe`, `provider-restart`, `view-rebuild`, `restart-required`), apply/rollback duration, and the application-local configuration generation (ADR-0002) | Fixed-window counters and bounded histograms; collection disableable | Metrics endpoint of the control plane; overlay; `doctor` |
| Traces | Correlation IDs (`traceId`) threading raw input → normalized event → target path → command → state change → invalidation → layout → paint → backend commit, per [file 10, Schema 11.2] correlation | Bounded trace buffer; sampling for high-frequency chains; sensitive fields redacted before entry | Inspector event view; replay correlation |
| Debug overlay | Layout boxes, clipping rectangles, focusability/tab order, dirty/damaged regions, repaint-frequency heatmap, cell-width anomalies, z-order and hit-test targets | Frame-local; no retention | In-application overlay |
| Inspector | §14.4.2 views | Bounded event/invalidation history | In-application + headless `inspect` |
| `doctor` | Environment report: implementation and framework versions, OS, terminal environment and dimensions, backend availability, detected capabilities, locale/encoding, Unicode width dependencies, plugin registry with origins, writable persistence/cache paths, secret-provider reachability, common misconfiguration warnings | Snapshot report; diagnostic only (AVUI-CLI-011) | CLI; `--format json` |
| Crash reports | Sanitized bundle: application/framework versions, platform, terminal profile, lifecycle state at failure, recent bounded event trace, exception chain with AVUI-PLG-023 fields | Bounded; full widget text and provider payloads excluded by default (may contain secrets) | File written on fatal paths; referenced by diagnostics |
| Frame stats | Per-frame stage durations and damaged-region sizes, per [file 04, §5.2] | Sliding window (default 240 frames) | Overlay; inspector; tag-scoped telemetry |
| Provider health | Per-provider state ([file 06] lifecycle), latency, error counts, staleness, retry state | Fixed windows; counters only | Inspector providers view; `doctor` |
| Invalidation call-site diagnostics | Each invalidation carries its originating call site (debug builds) and invalidation class | Bounded history (default 1,024 entries) | Inspector invalidations view; traces |

**Table 14.21 — Normative requirements: observability signals**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-OBS-001 | The implementation MUST emit structured logs through the named loggers of Table 14.20 with structured fields, per-category levels, and sampling for high-frequency categories. | Unit or property test (log-fixture corpus); API surface inspection | core-1.0 | retained item 146; [SRC-A §28.2] |
| AVUI-OBS-002 | The implementation MUST collect the metric set of Table 14.20, with collection disableable and low overhead when enabled. | Performance gate (overhead ceiling); API surface inspection | core-1.0 | retained item 146; [SRC-A §28.3] |
| AVUI-OBS-003 | Commands, provider requests, and frames MUST carry correlation IDs threading the pipeline stages of Table 14.20, correlatable with the trace IDs of [file 10, Schema 11.2]. | Acceptance scenario run (trace-correlation scenario); Unit or property test | core-1.0 | retained item 146; [SRC-A §28.4]; [SRC-C N-58] |
| AVUI-OBS-004 | Every observability buffer MUST be bounded per Table 14.20; unbounded memory growth under sustained signal volume MUST NOT occur. | Soak, fuzz, or failure-injection run (RSS ceiling under event flood); Complexity or resource-bound analysis | core-1.0 | retained item 146; retained item 151 |
| AVUI-OBS-005 | Debug mode MUST offer the overlay set of Table 14.20 (layout boxes, clipping, focusability, damaged regions, repaint heatmap, cell-width anomalies, z-order/hit-test targets). | Headless golden display-list test (overlay corpus); Documented manual procedure | staged-1.0 | retained item 146; [SRC-A §28.6] |
| AVUI-OBS-006 | `doctor` MUST report the environment fields of Table 14.20 and MUST remain diagnostic-only (AVUI-CLI-011). | Acceptance scenario run (doctor scenario, `--format json`); CI matrix entry | core-1.0 | retained item 146; [SRC-A §28.7] |
| AVUI-OBS-007 | Fatal paths MUST produce a sanitized crash report per Table 14.20; full widget text and provider payloads MUST NOT be included by default. | Soak, fuzz, or failure-injection run (crash corpus, redaction sweep) | core-1.0 | retained item 146; [SRC-A §28.8]; D-33 |
| AVUI-OBS-008 | Per-frame stage durations and damaged-region sizes MUST be exposed as frame stats over a bounded sliding window. | Performance gate; Unit or property test | core-1.0 | retained item 146; retained item 151 |
| AVUI-OBS-009 | Provider health (state, latency, errors, staleness, retries) MUST be surfaced per provider through the inspector and `doctor`. | Acceptance scenario run (degraded-provider scenario); Unit or property test | core-1.0 | retained item 146; [SRC-A §28.3] |
| AVUI-OBS-010 | Invalidations MUST carry originating call-site diagnostics in debug builds, classified by invalidation class, over a bounded history. | Unit or property test; Specification review | staged-1.0 | retained item 146; retained item 151 |

#### 14.4.2 The visual dev inspector

The inspector is a first-class development surface — an in-application overlay composed from ordinary widgets, equally available headless through the CLI `inspect` command ([file 07, §8.6.1]) — presenting nine synchronized views of the live application [SRC-C N-41; SRC-A §28.5]: the widget **tree** (IDs, types, tags, lifecycle states), **tags** (per-node tags with provenance, and the live-index query plans of [file 08, §9.3]), **styles** (resolved values with source and precedence chain per node), **layout** (geometry, clipping, measure/arrange results), **focus** (focus path, scopes, tab order), **providers** (health per AVUI-OBS-009), **bindings** (binding graph, latest values, quality/freshness, errors), **events** (the bounded event stream with correlation IDs), and **invalidations** (the bounded history of AVUI-OBS-010). Three interactions make it a debugging tool rather than a dashboard: **tag-query filtering** — any view can be filtered by a tag query of [file 08, §9.2], so "show me everything tagged `@prod` and its provider errors" is one expression; **hit-test node selection** — clicking (or headless-addressing) a cell selects the node that would receive events there, via the hit-testing of [file 04]; and **why-explanations** — for any selected node, the inspector explains *why* a style value resolved (the full precedence chain of [file 04, §5.5]: defaults, theme, selectors, pseudo-states, inline, with the winning source location) and *why* a layout decision happened (the measure/arrange inputs, constraints, and overflow handling that produced the node's geometry). The inspector reads through the same control-plane envelope as external agents ([file 10, §11.2.1]): there is no privileged introspection channel, which keeps the semantic tree, the CLI, and the overlay consistent by construction.

**Table 14.22 — Normative requirements: the dev inspector**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-OBS-011 | The inspector MUST provide the nine views — tree, tags, styles, layout, focus, providers, bindings, events, invalidations — over the live application, and MUST be reachable headless through the CLI `inspect` surface. | Headless golden display-list test (inspector corpus); Acceptance scenario run (CLI inspect) | staged-1.0 | [SRC-C N-41]; [SRC-A §28.5] |
| AVUI-OBS-012 | Inspector views MUST be filterable by tag query, and hit-test node selection MUST resolve a cell position to the node that would receive events there. | Unit or property test (filter/hit-test fixtures); Headless golden display-list test | staged-1.0 | [SRC-C N-41]; [SRC-C N-22] |
| AVUI-OBS-013 | For any selected node the inspector MUST produce why-explanations: the winning style source with its precedence chain and source location, and the layout constraints and measure/arrange inputs that produced its geometry. | Acceptance scenario run (why-explanation scenario); Unit or property test | staged-1.0 | [SRC-C N-41] |
| AVUI-OBS-014 | Inspector reads MUST flow through the control-plane envelope of [file 10]; a privileged introspection channel bypassing it MUST NOT exist (AVUI-CTL-011). | Protocol conformance test (envelope corpus); Specification review | core-1.0 | [SRC-C N-41]; D-28 |

#### 14.4.3 The bounded time-travel debug buffer

Debugging transient UI faults needs history, not just state [SRC-C N-42]. The time-travel debug buffer is a bounded ring capturing recent normalized input events, provider deltas, scheduler ticks, and resulting display-list frames (defaults: 1,024 events and 120 frames, each configurable downward), maintained only in debug or headless sessions because of its cost. Scrubbing moves a cursor through the history: in the debug overlay the operator steps backward and forward through frames with their causative events; in headless mode the same cursor is scriptable, so a failing acceptance scenario can dump "the 20 frames before the divergence" as evidence. The buffer shares the redaction pipeline of §14.2.1 — secrets and `sensitive`-classified content are excluded by default before entry, so enabling time travel never creates a shadow credential store — and it is the in-memory basis of on-disk recording: `avui record` finalizes the live buffer plus continued capture into the `avui.record/v1` envelope, so an operator who reproduces a bug interactively can save exactly the history that contains it.

**Table 14.23 — Normative requirements: time-travel buffer**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-OBS-015 | A bounded time-travel buffer MUST capture recent events, provider deltas, ticks, and frames with configurable bounds, and MUST support scrubbing in the debug overlay and scripted scrubbing in headless mode. | Acceptance scenario run (scrub scenario); Unit or property test (bound fixtures) | staged-1.0 | [SRC-C N-42] |
| AVUI-OBS-016 | The time-travel buffer MUST apply the §14.2.1 redaction pipeline before entry; secrets MUST NOT be retained by default, and saving the buffer to a recording MUST produce a valid `avui.record/v1` envelope. | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | staged-1.0 | [SRC-C N-42]; [SRC-C N-38] |

#### 14.4.4 Tag-scoped telemetry and the operator audit log

Tag-scoped telemetry emission realizes N-25: the semantics — attribution by membership at emission time, the four series, the 32-query ceiling, fixed-window counters — are owned by [file 08, §9.6.3] (AVUI-TAG-026); this chapter owns the plumbing. Telemetry series are emitted into the metrics signal of Table 14.20, displayed in the debug overlay, and queryable through the control plane, so "frame cost aggregated over `@agent:planner`" is answerable from the same pipeline as every other metric.

The operator audit log records consequential local actions for agent harnesses and admin consoles: commands invoked, approvals (mirroring [file 09, Table 10.6]), exports (AVUI-SER-018), process executions ([file 06] command providers), file writes, and configuration reloads [SRC-C N-40; D-33]. Records reuse the `avui.audit/v1` schema of [file 10, Schema 11.2] verbatim — event meanings stay owned by file 10 — with the reserved session `internal` for local initiators, as defined by [file 10, §11.7.3]. This chapter owns storage, retention, and integrity [RAT §4]:

**Schema 14.2 — Operator audit log storage envelope (`avui.auditlog/v1`)**

```json
{
  "segment": { "schema": "avui.auditlog/v1", "segmentId": "seg_0042", "app": "agent-console",
               "opened_ms": 1787702400000, "closed_ms": null, "prevSegmentDigest": "sha256:81ab…" },
  "records": [
    { "record": { "$schema": "avui.audit/v1", "…": "…" },
      "offset": 10231,
      "prevRecordDigest": "sha256:0d4e…",
      "recordDigest": "sha256:9f02…" }
  ]
}
```

Field contract: the log is an append-only sequence of JSONL segment files in the §14.1.2 state directory (`audit/` subdirectory, same 0600/0700 rules). Each segment header carries its `segmentId`, `app`, open/close timestamps, and `prevSegmentDigest` chaining it to the previous segment. Each line wraps one Schema 11.2 record with its monotonic `offset` and a `recordDigest` chained through `prevRecordDigest`, making deletion or reordering of records detectable — tamper evidence, not tamper proofing; the threat model of [file 14] scopes what this does and does not claim. Retention is bounded (defaults: 10,000 records or 32 MiB, whichever first; configurable downward): when the bound is reached the oldest sealed segment is retired and an eviction record — itself an audit record — is written, so gaps are never silent, mirroring the eviction rule of [file 10, §11.7.3]. Redaction runs before write (AVUI-SER-004 filters; policy owned by [file 14]): secrets never reach the log, and `payloadDigest` commits to pre-redaction payloads without storing them.

**Table 14.24 — Normative requirements: telemetry and operator audit log**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-OBS-017 | Tag-scoped telemetry series of [file 08, §9.6.3] (AVUI-TAG-026) MUST be emitted into the metrics pipeline, displayed in the debug overlay, and queryable through the control plane. | Unit or property test (series fixtures); Acceptance scenario run (telemetry scenario) | staged-1.0 | [SRC-C N-25] |
| AVUI-OBS-018 | The operator audit log MUST record commands invoked, approvals, exports, process executions, file writes, and configuration reloads as `avui.audit/v1` records with mandatory trace IDs. | Acceptance scenario run (audit-correlation scenario); Schema validation test | staged-1.0 | [SRC-C N-40]; D-33 |
| AVUI-OBS-019 | Audit storage MUST be append-only JSONL segments per Schema 14.2 with digest-chained records and segments; retention MUST be bounded with rotation, and every eviction MUST itself be recorded. | Unit or property test (rotation/chain fixtures); Soak, fuzz, or failure-injection run (tamper corpus) | staged-1.0 | [SRC-C N-40]; [RAT §4] |
| AVUI-OBS-020 | Redaction MUST run before any audit record is written; secrets MUST NOT reach the log, and `payloadDigest` MUST commit to pre-redaction payloads without storing them. | Soak, fuzz, or failure-injection run (redaction sweep); Schema validation test | staged-1.0 | [SRC-C N-40]; [SRC-C N-58]; D-33 |

#### 14.4.5 Documentation and executable examples

Documentation is a deliverable with the same verification discipline as code [retained item 141]. The required set, expanded for the full approved scope:

**Table 14.25 — Documentation set and executable examples**

| Document / example set | Content | Verification |
|---|---|---|
| Getting started (C++, Python) | Install, first application, first declarative document | Executed in CI as smoke examples |
| Concepts guide | Application/View/Widget/Provider/Command model, modes, determinism boundary | Reviewed against files 02–03 |
| Configuration reference | `avui.app/v1` key-by-key, generated from the normative JSON Schema | Schema-derived; drift fails CI |
| Widget catalog guide | Per-widget usage cross-referencing [file 05] | Examples executed headlessly |
| Provider/command authoring | Execution forms, scheduling, parsing, backpressure per [file 06] | Examples executed in CI |
| Plugin authoring | Registries, lifecycle hooks, packaging, supply-chain metadata per §14.3 | Example plugin built and loaded in CI |
| Binding guides (C, Rust, Go, C#, Swift) | C ABI usage per [file 11], one minimal embedding per language | Binding smoke test per language |
| Agent harness guide | Building an agent console on the [file 09] profile, approvals, persistence | Example harness run headlessly |
| Migration guide | Legacy AVUI/AVUI2 mapping per [file 15] | Mapping examples validated |
| API reference (C++, Python) | Generated from annotated public surface per Table 14.17 | Generation in CI; staleness fails |

The obligation that makes this table honest: every code example in the documentation set is an *executable example* — extracted and run (headless where UI is involved) in CI — so documentation cannot silently rot against the implementation. Reference applications — the larger showcase programs and their acceptance gates — remain allocated to [file 15].

**Table 14.26 — Normative requirements: documentation and examples**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-OBS-021 | The documentation set of Table 14.25 MUST be published, covering C++, Python, the bindings, and the agent harness, with the configuration reference generated from the normative schema. | Delivery-pipeline inspection; Specification review | staged-1.0 | retained item 141 |
| AVUI-MAINT-003 | Every code example in the documentation set MUST be executable and MUST be run in CI; an example failing to execute MUST fail the documentation build. | Packaging/install test in CI; CI matrix entry | staged-1.0 | retained item 141 |

### 14.5 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Initial draft of chapter 14 per outline §14 and ratifications: `avui.snapshot/v1` envelope (Schema 14.1) with opt-in fields, sensitivity classes (Table 14.1), migrations, two-phase restore, and stale-ID policy; storage mechanics with platform locations (Table 14.3), atomic writes, backup, locking, 0600/0700 modes; export distinct from snapshots with formula sanitization and overwrite confirmation; session persistence integration with save/migrate/restore stale-ID worked example; record/replay format and mechanics for application streams and protocol traffic; typed registries (Table 14.9), duplicate/override rules, controlled discovery with lifecycle hooks (Table 14.12), plugin trust and supply-chain metadata, DI with scopes (Table 14.15), API classification (Table 14.17) with SemVer/deprecation, structured exception hierarchy, stdio discipline; observability signal matrix (Table 14.20), dev inspector, time-travel buffer, tag-scoped telemetry emission, operator audit log storage envelope (Schema 14.2) with bounded retention and digest chaining; documentation and executable-examples obligation. | AVUI-SER-001…026; AVUI-PLG-001…028; AVUI-OBS-001…021; AVUI-MAINT-001…003 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Review revision pass: aligned the operator-audit-log reserved session with file 10 (`internal`, [file 10, §11.7.3]); corrected Table 14.9 — `schema` validates at stage 5 (structural/schema validation) of the [file 07, Table 8.8] pipeline and `factory` now cites AVUI-CFG-011 / [file 07, §8.2.3]; repointed cross-references (`persistence:` declaration to [file 07, §8.2.1], live-index query plans to [file 08, §9.3], style precedence chain to [file 04, §5.5]); added bounded snapshot size/write-frequency defaults and configurability (§14.1.2) with new requirement AVUI-SER-027; realized REQ-13-02 export details — export-what-I-see vs export-all scopes, worker-side non-blocking execution, CSV pinned to RFC 4180 — with new requirement AVUI-SER-028; stated the reverse-domain namespace convention for third-party registered names (§14.3.1); bound the Table 14.5 sanitization keyword to AVUI-SER-016; normalized verification-phrase capitalization to the [file 00, §1.3.1] registry; moved cross-chapter canonical IDs out of provenance columns into statement text (AVUI-DOM-007, AVUI-RUN-002, AVUI-RUN-005, AVUI-RUN-007, AVUI-CLI-011, AVUI-CTL-011, AVUI-TAG-026). | AVUI-SER-003, 016, 018, 023, 027 (new), 028 (new); AVUI-PLG-001, 003, 011, 017, 026; AVUI-OBS-006, 014, 017 | independent reviewer (revision pass) / orchestrator |
| 1.0.0-draft.0 | 2026-08-31 | Implementation reconciliation made the existing dotted declaration spelling explicit: `<stable-id>.<field-key>` resolves the longest stable-ID prefix, then snapshots store the resolved ID and local key separately. This removes ambiguity for stable IDs containing dots without changing AVUI-SER-003. | AVUI-SER-003 (prose clarification only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation aligned the session migration example with Schema 10.1 and the mounted adapter: version 3 adds the `viewport` object when absent, layout persists stable split IDs plus integer weights, and stale split diagnostics identify the `agent-session` section. Also corrected the `snapshot.capture` article. No requirement changed. | AVUI-SER-006…008, AVUI-SER-019…020 (example correction only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation corrected the session example's declaration step: the `agent-repl` profile owns its Table 10.10 fields automatically, widget opt-in switches govern sensitive content, and `settings.agent_model` supplies the model default/schema; these fields are not duplicated under generic `persistence.fields`. No requirement changed. | AVUI-SER-019…020 (example correction only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation confirmed the worked v2→v3 agent-session migration as the concrete runtime contract: add a neutral null-anchor/following viewport only when absent, revalidate the complete current top-level field set, restore in memory before frame one, and defer the version-3 disk rewrite until the next save. No requirement changed. | AVUI-SER-006…008, AVUI-SER-019…020 (implementation binding only) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation removed an undefined “snapshot section index” implication: Schema 14.1 carries one `agent-session` section for the active application snapshot, `fields.session.id` is its resume key, and primary/backup files are recovery storage rather than a multi-session archive. No requirement adds a separate index or discovery API. | AVUI-SER-019…020 (prose clarification only) | implementation reconciliation / pending review |
