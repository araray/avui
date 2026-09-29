# ADR-0004: Per-widget persisted-state versioning and migration for custom widgets

- **Status:** accepted (coordinator proxy, 2026-09-03; owner ratification review pending at the B00 batch gate) — was: proposed — owner-ratified 2026-09-29 (P4: all ok)
- **Date:** 2026-09-03
- **Supersedes / reopens:** none directly — it operationalizes AVUI-WID-033 and
  AVUI-WID-035 (spec file 05, §6.5/Table 6.9) and reconciles them with
  AVUI-SER-002/004/006/008 (spec file 13, §14.1) and the registry entry schema
  of Table 14.9 (spec file 13, §14.3.1). It proposes no reopening of a ratified
  D/C decision; it resolves an implementation seam the normative chapters leave
  undefined.

## Context and new evidence

Both widget registries already retain a state version
(`python/avui/widget/registry.py` `WidgetRegistration.state_version`;
`cpp/include/avui/widget/registry.hpp` `state_version`), and both realizations
capture widget state today as one flat `avui.widgets/v1` snapshot section whose
`fields` map is `{stable-id: {field-key: value}}`
(`python/avui/config/runtime_host.py` `_capture_persistence_section`;
`cpp/src/config/runtime_host.cpp` `capture_snapshot_section("avui.widgets/v1", 1, …)`).
The section is registered at a fixed version 1 with no migration chain in either
realization (`python/avui/config/persistence_runtime.py`
`prepare_runtime_restore`; `cpp/src/config/persistence_runtime.cpp`).

Three normative obligations are therefore unimplemented as specified:

1. **AVUI-WID-033** — "Custom widget state MUST round-trip through
   `avui.snapshot/v1`; a snapshot from a lower state version MUST migrate
   through the declared migration path, and a snapshot from a higher version
   MUST be rejected with a log entry and a reset to defaults." There is no
   per-widget version envelope, no declared migration path carried by
   registration, no higher-version rejection, and no reset-to-defaults path.
2. **AVUI-WID-035** — custom widgets must participate in "persistence migration
   … identically to built-ins"; nothing built-in exercises a per-widget
   migration either, and there is no conformance fixture proving parity.
3. **Spec file 05, §6.5 item 7** — "Declared fields, sensitivity classification,
   and the version-to-version migration functions are part of registration."
   `WidgetRegistration` carries `state_version` but no declared persisted fields
   and no migration functions; the sparkline worked example's
   `migrate_state(state, from_version)` hook (§6.5.2) does not exist in either
   runtime.

Additionally, two normative tensions must be settled before implementation:

- **Declaration-source tension.** AVUI-SER-002 permits serialization of fields
  "explicitly declared under `persistence:`" only, while §6.5 item 7 places the
  custom widget's persisted fields and sensitivity classification in
  *registration*. Without a rule, either custom widgets can never persist
  (contradicting AVUI-WID-033) or an undeclared runtime surface starts writing
  snapshot bytes (violating AVUI-SER-002's opt-in posture).
- **Version-scope tension.** AVUI-SER-006 skips an entire section whose version
  is newer than the runtime understands, while AVUI-WID-033 demands a
  higher-version snapshot be "rejected with a log entry and a reset to
  defaults" — a per-widget outcome, not a section-level one. The two clauses
  must be assigned to different layers before either can be implemented.

The per-section migration engine (`SectionMigrationRegistry` and its C++
counterpart) already provides the mechanics this ADR reuses: monotonic integer
versions, adjacent pure migration steps applied in memory on deep copies,
current-schema re-validation after migration, and closed diagnostic codes
(`unknown-schema`, `unsupported-older-version`, `unsupported-newer-version`,
`missing-migration`, `migration-failed`, `validation-failed`).

## Decision

### 1. A separate `widget-state` section; `avui.widgets/v1` untouched

Custom-widget persisted state is carried in a new section of the existing
`avui.snapshot/v1` envelope (Schema 14.1), not inside the legacy `widgets`
section:

- Section name: `widget-state`; section schema id: `avui.widget-state/v1`.
- The section's own `version` is the *envelope spelling* version (starts at 1)
  and is governed by AVUI-SER-006 exactly like any other section: monotonic,
  migrated in order, and skipped entirely with a diagnostic if newer than
  supported.
- The `avui.widgets/v1` section, its spelling, its version, and every existing
  `avui.snapshot/v1` artifact are unchanged. The `sections` map of Schema 14.1
  is already open (`additionalProperties`), so no envelope-schema change is
  required to carry the new section.

This keeps the two version scopes disjoint by construction: SER-006 governs the
section (container format); AVUI-WID-033 governs each widget entry's payload
version inside it.

### 2. Per-instance persisted identity

One entry per widget instance, keyed by the resolved stable ID (AVUI-SER-003;
selectors resolved at capture time; structural paths never persisted):

```json
"<stable-id>": {
  "type": "<registered widget name>",
  "state_version": <integer ≥ 1, uint32 domain>,
  "state": { … bounded JSON object … }
}
```

- `type` is the registered external name from the widget registry
  (AVUI-WID-032; reverse-domain form for third parties, e.g.
  `com.acme.sparkline`), never an implementation class or module path
  (AVUI-PLG-003).
- `state_version` is the widget registration's `state_version` value at capture
  time. Version `0` is reserved: a registration whose `state_version` is `0`
  declares "no persisted state" (the existing default), version `0` never
  appears in a written snapshot, and a stored `state_version` of `0` means
  "pre-envelope legacy field map" only inside migration lookup (§4).
- The per-widget *state schema id* is derived deterministically, not stored:
  `avui.widget-state/<registered-name>/v<state_version>`. Deriving avoids
  schema-id drift between `type`/`state_version` and a separately stored
  string; diagnostics cite the derived id.
- `state` is a finite, canonical-JSON-serializable object — no callables
  (AVUI-WID-034), no `NaN`/`Infinity`, nesting depth ≤ 32 (the registered
  include-expansion depth default of [file 07, §8.3.1]), and a per-entry byte
  ceiling `persistence.max_widget_state_bytes` (default 65536, minimum 1024,
  overridable downward only in restricted posture, mirroring the
  `persistence.max_size_bytes` posture of §14.1.2).
- Entries are emitted in ascending stable-ID order so capture is
  byte-deterministic.
- A section carries at most 4096 entries; the section participates in the
  envelope `integrity.digest` like every other section (AVUI-SER-005); no
  separate per-widget digest is introduced.

### 3. Capture opt-in and the declared-field relationship

The effective persisted field set of a custom widget instance comes from
*registration*, honoring AVUI-SER-002's opt-in posture through one new
application-level switch:

- `persistence.widget_state: off | capture` — **default `off`**. With the
  default, behavior is byte-identical to today: nothing new is serialized, and
  existing snapshots and tests are unaffected.
- With `capture`, each widget's registration-declared persisted fields are
  serialized under its per-instance envelope. The registration grows a
  `persisted_fields` list of `{key, type, default, sensitivity, phase}` entries:
  - `key` is a widget-local field key (no stable-ID prefix);
  - `type` and `default` follow the existing `PersistenceField` value domains;
  - `sensitivity` is one of the Table 14.1 classes;
  - `phase` is `builder` or `mounted` (default `mounted`), mapping the entry
    onto the two-phase startup restore of AVUI-SER-007.
- The legacy path is unchanged: config-declared `persistence.fields` entries
  spelled `<stable-id>.<field-key>` ([file 07, §8.2.1]) continue to be captured
  into `avui.widgets/v1` exactly as today. The two paths may address the same
  widget instance but never the same resolved object field; the existing
  duplicate-resolved-key check extends to cover the union.
- A widget whose registration declares no persisted fields produces **no entry
  at all** — no empty envelopes are written.
- Capture reads widget state only through the existing declared-field capture
  machinery on the single writer; a field whose live value fails its declared
  value domain is excluded with a capture diagnostic, never silently coerced.

### 4. Migration lookup, purity, and atomicity

Restoring an entry for a widget whose registered type is present and whose
`state_version` is lower than the registration's current version applies the
widget's declared migration chain:

- **Chain location.** Migration functions are declared in registration metadata
  (`state_migrations`: map of `from_version` → pure callable), not discovered by
  executing widget code. The §6.5.2 sketch's `migrate_state` method remains a
  permitted *spelling* — a thin instance method delegating to the registered
  module-level function — but the registered chain, not the method, is the
  contract. This is what makes chain validation possible without factory
  execution.
- **Registration-time completeness.** At registration, the chain is validated
  for adjacency and completeness: for every `v` in
  `[minimum_state_version, state_version)`, exactly one function must exist; a
  hole is a registration error (fail-fast under AVUI-PLG-005/007, reported on a
  pristine terminal), never a restore-time surprise. `minimum_state_version`
  defaults to `1`; a widget that accepts pre-envelope legacy payloads declares
  `0` and registers the legacy step (the sparkline example's
  `state_version: 0 → 1` migration that drops the legacy `window` field).
- **Lookup is adjacent.** A snapshot at version `n` is migrated by applying
  `n → n+1 → … → current` in order, reusing `SectionMigrationRegistry`
  semantics; there is no arbitrary-jump or "best-effort nearest" lookup.
- **Purity.** Every step receives a deep copy and must return a fresh mapping;
  no I/O, no painter, no writer access, no clock, no provider reads, no
  callbacks into other subsystems. Identical input yields identical output
  (determinism invariant). Migration results are re-validated against the
  registration's current declared field domains before use.
- **Atomicity.** Migration runs entirely in memory at load/plan time before any
  mutation (AVUI-SER-006); the on-disk snapshot is rewritten at migrated
  versions only on the next save; live `snapshot.restore` applies the fully
  migrated plan as one rollback-capable writer transaction per §14.1.1.

### 5. Failure rules — exact table

Per-entry problems never reject the section and never block other widgets
(restore stays "worst case defaults plus diagnostics", §14.1.1). Diagnostic
codes extend the existing closed diagnostic taxonomy and are counted and listed
through `inspect`/`doctor` alongside stale-ID counts (AVUI-SER-008).

| # | Condition at restore | Outcome | Diagnostic (code; stable-ID and type named) |
|---|---|---|---|
| 1 | `type` not registered in the widget registry (plugin removed, hardened mode) | Entry ignored; all its fields get declared defaults; restore proceeds | `snapshot.widget-state.unknown-type` |
| 2 | Widget ID absent from the current tree | Existing stale-ID policy (ignored, counted) | existing `stale id` diagnostic, section `widget-state` |
| 3 | `state_version` > registration's current | Widget reset to declared defaults; restore proceeds (AVUI-WID-033 "rejected with a log entry and a reset to defaults") | `snapshot.widget-state.unsupported-newer-version` (names stored version and supported range) |
| 4 | `state_version` ≥ 1 with a missing adjacent migration step | Widget reset to declared defaults | `snapshot.widget-state.missing-migration` |
| 5 | Migration function raises, returns a non-mapping, or returns values violating the current declared field domains | Widget reset to declared defaults; sanitized bounded detail; no exception text retained | `snapshot.widget-state.migration-failed` |
| 6 | Entry malformed (missing `type`/`state_version`/`state`, wrong domains, non-finite JSON, depth > 32, oversize) | Entry ignored | `snapshot.widget-state.invalid-entry` |
| 7 | Payload exceeds `max_widget_state_bytes` | Capture: field set for that widget excluded with a diagnostic; previous file untouched. Restore: entry ignored | capture `snapshot.widget-state.oversize`; restore shares #6 |
| 8 | Section envelope newer/unknown (`avui.widget-state/v1` version newer than supported, or unregistered schema) | Whole section skipped per AVUI-SER-006 | existing `unsupported-newer-version` / `unknown-schema` section diagnostics |
| 9 | Declared field absent from the stored `state` object | Field receives its declared default (symmetry clause of AVUI-SER-008) | none (expected) |
| 10 | `secret`-classified value reaches capture | Field excluded; capture diagnostic (never persisted in any form, AVUI-SER-004) | `snapshot.widget-state.secret-refused` |

Containment class: cases #1, #4–#7 are plugin/widget-callback failures at the
restore boundary — contained as structured diagnostics; they never propagate as
ordinary fatal errors, and process-fatal conditions are never swallowed
(invariants 3 and 4). Case #5 never retains arbitrary exception text; the
diagnostic names the widget, the failing step's version pair, and nothing else.

### 6. Restore scoping: the affected widget only

Per-entry failures (#1–#7) default **only the affected widget**; all other
entries apply normally. A `widget-state` section is rejected (skipped) only for
envelope-level conditions (#8), never because of a per-widget entry. This is the
explicit reconciliation of AVUI-WID-033 with AVUI-SER-006: SER-006 governs the
section's envelope version; WID-033 governs payload versions inside it.

### 7. Redaction, integrity, diagnostics, audit, and safe mode

- **Redaction/integrity.** Every registration-declared field carries a
  Table 14.1 class; `sensitive` values pass the configured redaction filters
  before write and matched entries are excluded; `secret` values are never
  persisted (case #10). The section is inside the envelope and covered by
  `integrity.digest`; no separate digest is defined (AVUI-SER-004/005).
- **Diagnostics.** All new codes appear in the bounded migration/restore
  diagnostics reported through `inspect` and `doctor`, sorted by stable ID.
- **Audit.** No new audit event kind is introduced: automatic startup restore is
  not an operator action, and the live control-plane path already emits
  correlated `snapshot.capture`/`snapshot.restore` audit records under
  [file 10, Table 11.5]. The restore *result* gains additive, bounded per-widget
  outcome counts (`applied`, `defaulted`, `ignored`) so the S3 restore audit
  trail reflects what actually happened; event meanings remain owned by file 10.
- **Safe mode** ([file 09, §10.5.4]; AVUI-AGT-024): safe mode loads no plugins,
  so custom types are unregistered and their entries fall under case #1; safe
  mode itself performs no snapshot restore. Validation and restore *planning*
  consult registry metadata only.

### 8. No factory execution during validation

Registration validation, snapshot load, migration, and restore planning use
registry metadata (`lookup`, `persisted_fields`, `state_migrations`,
`state_version`) only. Factories run exclusively when a real widget tree is
constructed for an interactive or headless session — never during
`validate`/`check`/`inspect`/`doctor` paths, never in safe mode, never inside a
migration step. This is testable directly: a conformance fixture registers a
widget whose factory counts invocations and asserts the count is zero after a
full capture/migrate/restore-planning pass against a fixture snapshot.

### 9. Built-in/custom/plugin parity and conformance fixtures

- Built-in widgets are ordinary registry occupants (origin `avui-core` per
  [file 13, §14.3.2]; current registrations use the spelling `core` — see the
  discrepancy note below; built-ins already register `state_version = 1`) and
  participate through the identical registration-metadata path. Nothing in the
  mechanism special-cases any origin spelling; AVUI-WID-035 parity is
  structural, not duplicated code.
- **Conformance fixture (required for closure of AVUI-WID-033/035):** a shared
  canonical corpus — fixture files `widget_state_v0.json`, `widget_state_v1.json`,
  `widget_state_v2.json` (sparkline state at versions 0/1/2, including the
  legacy `window` field in v0) placed in both `tests/persistence/` (C++) and the
  Python tree — byte-stable across runtimes (invariant 10). Required assertions:
  (a) round-trip capture→restore→capture is byte-identical canonical JSON at
  every supported version; (b) the full version matrix migrates `0→1` and
  `1→2`, rejects `3` with a reset-to-defaults and a named diagnostic; (c) the
  factory-invocation counter of §8 stays at zero during validation; (d) a
  migration function that throws resets only its widget, leaving other entries
  applied.

### 10. Compatibility with existing `avui.snapshot/v1` artifacts

None required. Existing artifacts contain no `widget-state` section; every
registration-declared field therefore receives its declared default under
case #9 symmetry, with zero diagnostics. `avui.widgets/v1` continues at
version 1 unchanged. The first save after the upgrade writes the new section
alongside the legacy one; the legacy section keeps its existing semantics so
config-declared fields remain readable by older runtimes for as long as an
application ships both declaration paths.

## Wire examples

**Capture (state version 1, opted in, `sensitivity: public` field only):**

```json
"sections": {
  "widgets": {
    "schema": "avui.widgets/v1", "version": 1,
    "fields": { "metrics-spark": { "last_value": 42.5 } }
  },
  "widget-state": {
    "schema": "avui.widget-state/v1", "version": 1,
    "fields": {
      "metrics-spark": {
        "type": "com.acme.sparkline",
        "state_version": 1,
        "state": { "last_value": 42.5 }
      }
    }
  }
}
```

**Newer-version rejection (stored `state_version: 3`, registration at 2):**
entry not applied; widget mounts with declared defaults; diagnostic
`snapshot.widget-state.unsupported-newer-version` names
`metrics-spark`, `com.acme.sparkline`, stored version `3`, supported `1..2`.

**Legacy migration (stored `state_version: 1`, registration at 2, chain
`1→2` drops `window` and adds `sensitivity`):** stored
`{"last_value": 1.0, "window": 30}` migrates in memory to
`{"last_value": 1.0, "sensitivity": "public"}`, re-validates, applies; the
on-disk file stays at version 1 until the next save (§14.1.1).

## Alternatives considered

- **Nested envelope inside `avui.widgets/v1` (bump to version 2).** Rejected:
  forces a wrapping migration over every existing artifact, entangles
  config-declared legacy field maps with the new envelope spelling, and couples
  the SER-006 section-skip rule with the WID-033 per-widget rule in one object.
- **Widget-level capture without an application opt-in.** Rejected: silently
  widens the serialization surface, contradicting AVUI-SER-002's opt-in
  posture.
- **Deriving the migration chain by introspecting a `migrate_state` method at
  registration.** Rejected: determining which versions a method handles
  requires executing widget code during registration/validation, conflicting
  with the no-factory-execution and no-hidden-ambient-execution invariants.
- **Rejecting the whole section on a higher per-widget version.** Rejected:
  contradicts the §14.1.1 principle that the worst case is defaults plus
  diagnostics for exactly the affected object, and would let one stale plugin
  take down unrelated persisted state.

## Affected canonical requirement IDs

- AVUI-WID-033 — implemented as specified here (per-widget version envelope,
  adjacent migration chain, newer-version rejection with reset to defaults).
- AVUI-WID-035 — parity mechanism and conformance fixture defined (§9).
- AVUI-WID-032/034 — registration metadata gains `persisted_fields` and
  `state_migrations`; no-callables-in-state is enforced by the JSON-domain rule.
- AVUI-SER-002/003/004/005/006/007/008 — unchanged; the new section reuses
  their machinery, with the SER-006/WID-033 scope reconciliation recorded in §6.
- AVUI-PLG-002/003/005/007/015 — registration-time chain completeness,
  name-not-path identity, fail-fast reporting, and `doctor` surfacing of custom
  widget state versions and migration coverage.
- AVUI-SER-027 — `persistence.max_widget_state_bytes` participates in the same
  bounded-size posture.

## Affected chapter files (integration list for I00)

No normative chapter is edited by this ADR. The integrator should apply:

1. `docs/specs/05-widget-catalog.md` §6.5 — amend item 7 and the §6.5.2
   sketches: add `persisted_fields`, `minimum_state_version`, and
   `state_migrations` to both registration sketches; re-express the
   `migrate_state` method as the thin-delegate spelling; fix the sparkline
   "shared persistence declaration" to name the `widget-state` section.
2. `docs/specs/13-persistence-plugins-observability.md` §14.1.1 — add
   `avui.widget-state/v1` to the section-schema list (Schema 14.1 skeleton is
   already open-ended), state the SER-006/WID-033 scope reconciliation of §6,
   and extend the stale/defaults paragraph with the per-widget failure table.
3. `docs/specs/13…md` §14.3.1 — note that widget registrations carry the
   persisted-state metadata (Table 14.9 stays kind-generic; the widget-kind
   extension is declared in file 05).
4. `schemas/avui.snapshot.v1.schema.json` and the generated copies under
   `python/avui/schemas/` — document (and, if the appendix schema is
   generated, regenerate) the `widget-state` section; new
   `avui.widget-state/v1` appendix entry in file 16.
5. `docs/progress_matrix.md` — AVUI-WID-033/035 and the affected SER rows take
   this ADR as design evidence; implementation evidence follows the future
   implementation task.
6. `AGENTS_CONTEXT.md` — record the accepted decision.

## Migration impact

- Existing applications: none by default (`persistence.widget_state: off`).
- Existing snapshot artifacts: read unchanged; the new section simply appears
  on the next save.
- Existing custom-widget authors: registration gains required-nothing;
  persisted state is available only after adding `persisted_fields` and a
  migration chain — both opt-in.
- Downgrade: an older runtime that predates the section ignores it as an
  unregistered section schema (existing `unknown-schema` diagnostic), which is
  the defined, safe behavior.

## Discrepancy note discovered during drafting

Spec file 13, §14.3.2 states built-in framework entries are registered "with
origin `avui-core`", but both realizations register built-in widgets with
origin `"core"` (`python/avui/widgets/builtins.py`;
`cpp/src/widgets/builtins.cpp`). This ADR's parity argument is unaffected
(either spelling is an ordinary registry occupant), but the origin spelling
should be reconciled by the file 13 owner during integration — either the spec
concedes `core` or the registrations are renamed before third-party origins
appear in diagnostics.

## Acceptance record

```text
Decision ID: D3 (custom-widget persisted-state versioning)
Proposal path/commit: docs/decisions/ADR-0004-custom-widget-state-versioning.md (branch swarm/b00-D3, commit 66aed83)
Accepted outcome: ACCEPTED as proposed, with the integration edits of its "Affected chapter files" section applied at batch integration.
Owner/reviewer and date: batch coordinator accepting as owner proxy, 2026-09-03 (swarm pack 06-owner-decisions process; subject to owner ratification review at the B00 batch gate).
Normative chapters/tables changed: listed in "Affected chapter files" (applied by the batch integrator).
Schemas/catalogs/corpora changed: listed in "Affected chapter files" (applied by the batch integrator).
Compatibility/migration impact: as stated in the proposal's Compatibility/Migration sections.
Dependent tasks unblocked: B01-W1/W2 widget state migration and conformance kit
Rejected alternatives and why: as stated in the proposal's Alternatives section.
```
