# ADR-0003: Self-contained recording and replay reconstruction contract

- **Status:** accepted (coordinator proxy, 2026-09-03; owner ratification review pending at the B00 batch gate) — was: proposed — owner-ratified 2026-09-29 (P4: all ok)
- **Date:** 2026-09-03
- **Supersedes / reopens:** none — resolves an identified insufficiency in the
  drafting of AVUI-SER-021/023 (`docs/specs/13-persistence-plugins-observability.md`
  §14.2.1, Table 14.8) rather than reopening a ratified D/C decision. If the
  spec text is corrected per §8 of this document, this ADR is the record of the
  correction's rationale.

## Context and new evidence

AVUI-SER-021 fixes the recording header to "a metadata header (implementation,
configuration digest, application identity, schema version)", and AVUI-SER-023
requires verification replay to "feed recorded inputs, provider samples, and
clock values at recorded sequence positions and … reproduce the recorded display
lists exactly" on the headless deterministic runtime. Feeding recorded inputs
and samples through a runtime only reproduces display lists if the runtime is
running *the same application*. A configuration **digest** is not an
application definition: it can detect that a local document matches, but it can
never rebuild the view tree, bindings, providers, or theme on a machine that
does not have the reporter's document.

The current Python realization (`python/avui/persistence/recording.py`) is
honest about this: the header carries only the redaction-normalized
configuration digest, and `verify_recording` validates and re-renders the
*stored* canonical display lists through the real headless backend. It never
reconstructs an application and never produces new frames — which is exactly
the "Partial" status recorded for AVUI-SER-023 in `docs/progress_matrix.md` and
the standing note in `AGENTS_CONTEXT.md` ("Python SER-023 does not yet
reconstruct an application; … this needs an explicit self-contained
reconstruction contract rather than an invented embedded-config field"). Native
recording is absent entirely (no `cpp/` recording module; AVUI-SER-021…024 are
`staged-1.0`).

Meanwhile the CLI contract of AVUI-CLI-010 / [file 07, §8.6.1] is singular and
closed: `avui replay PATH` is *exactly* `avui run --replay PATH` "with no
document loaded". Replay therefore cannot take a configuration argument, mix a
document with a recording, or discover one ambiently. Combined with
AVUI-CLI-010's outcome clause ("replay MUST reproduce recorded frames without
live data sources, network, or the originating machine"), the only
spec-conformant conclusion is: **everything needed to reproduce the frames must
either be inside the recording, or replay must have a defined, truthful,
non-reconstructable fallback.** This ADR supplies both halves.

## Decision

### 1. What "reconstruct" means

Two application classes exist [file 03, §4.1; SRC-A §9.5], and the contract
treats them differently:

- **Declarative applications** — *reconstruction* means: replay builds the
  application through the ordinary declarative loader (the full ten-stage
  pipeline of [file 07, §8.5.1], including stage-10 construction proving,
  AVUI-CFG-028) from a **canonical redacted application document embedded in
  the recording** (§2), mounts it on the headless deterministic runtime with
  the recorded capability profile, feeds the merged recorded streams through
  the ordinary runtime queue and scheduler, and diffs each *newly produced*
  display list against the recorded display stream (AVUI-SER-023). A
  reconstructed replay that ends with all frames matching is a full
  SER-023 verification; anything less is the bounded failure modes of §6.
- **Embedded/library applications** — a recording made from an application
  built through the library API has no document, and the contract does not
  invent one. Such recordings carry `reconstruction.kind: "none"` (§3) and
  support exactly two replay forms: (i) **stored-frame verification** — the
  current semantics: each recorded `avui.display/v1` frame is validated and
  re-rendered through the real headless backend transaction path and compared
  to its stored snapshot — and (ii) **factory-supplied reconstruction** via
  the library API, where the *replier* supplies an in-process application
  factory (`replay(recording, factory=…)`). The factory is code on the
  replier's machine, never content in the file; the CLI never has a factory,
  so CLI replay of a `kind: "none"` recording is always stored-frame mode and
  its metadata reports `reconstructable: false`. A recorder for an embedded
  application MUST set `kind: "none"` and MUST NOT claim reconstructability
  (capability truth, invariant 7).

Stored-frame verification remains a first-class mode for declarative
recordings too: it is the fallback whenever reconstruction is unavailable or
refused (§6), and it is the mode that old fixtures and truncated recordings
keep passing.

### 2. Reconstruction source: embedded canonical redacted document

Of the three candidate carriers the embedded **canonical redacted normalized
`avui.app/v1` document** is chosen:

- an **artifact bundle** (directory/zip) breaks the single-shippable-file
  property that makes a recording a bug report ("shippable as a file",
  §14.2.1) and doubles the redaction surface;
- a **resolver-addressed immutable artifact** (lockfile `pkg:` references,
  [file 07, §8.3.3]) re-introduces exactly the dependencies AVUI-CLI-010
  forbids: package roots, caches, and possibly network resolution on the
  replaying machine, and fails the offline test whenever the reporter's
  package cache is not shipped;
- an **embedded document** has none of these problems: it is bounded by the
  existing document size limits, validates with the existing pipeline, and is
  already normalized and redaction-filtered at record time.

**Wire form.** The `avui.record/v1` envelope gains one *optional* top-level
member, `reconstruction`, adjacent to `header`:

```json
{
  "$schema": "avui.record/v1",
  "header": { "…unchanged…" },
  "reconstruction": {
    "kind": "declarative",
    "schema": "avui.app/v1",
    "redacted": false,
    "persistence_seed_applied": false,
    "document": { "application": { "…": "…" }, "…full normalized document…": "…" }
  },
  "streams": { "…unchanged…" },
  "redaction": { "…unchanged…" },
  "truncation": { "…unchanged…" },
  "integrity": { "…unchanged…" }
}
```

Field contract (closed set; readers reject unknown members with a structured
error, per the existing closed-key discipline):

- `kind` — `"declarative"` or `"none"`. `"none"` recordings omit `document`
  and carry exactly `{"kind": "none"}`.
- `schema` — the embedded document's schema identifier; for 1.0 always
  `avui.app/v1` (AVUI-CFG-012 governs future revisions; a recording whose
  embedded schema the reader does not support is `reconstruction-unavailable`,
  §6).
- `document` — the exact canonical JSON serialization of the normalized
  application document as the loader produced it at record time, after the
  redaction filter of §4. It is the document that `header.configuration_digest`
  commits to: implementations MUST satisfy
  `configuration_digest == sha256(canonical_json(document))` whenever `kind`
  is `"declarative"`, making the digest a verifiable binding rather than
  decorative metadata.
- `redacted` — true when the redaction filter altered the document; the
  recording is then a partial reconstruction (§4).
- `persistence_seed_applied` — true when a snapshot seed was loaded before the
  first recorded frame. Replay never loads snapshots (§5), so a seeded session
  is only partially reproducible; the flag makes that visible instead of
  silent.

**Recording lifecycle.** `record` embeds the document once, at recorder
construction, from the already-validated normalized document (the recorder is
constructed only after the full pipeline has accepted it — there is no
unvalidated execution path, AVUI-CLI-002). The document is immutable for the
life of the recording.

**Offline behavior.** Reconstruction consumes the embedded document and the
recorded streams only. It MUST NOT resolve package imports from disk or
network, contact secret providers, read snapshots, or perform ambient
discovery of any kind. A declarative document whose construction requires
anything external is handled by §6, never by reaching out.

### 3. Header and envelope revision (adjacent migration, existing v1 preserved)

- `$schema` stays `avui.record/v1`; `reconstruction` is an additive optional
  member. **Existing v1 fixtures remain byte-valid and byte-unchanged**: the
  integrity digest is computed over the whole document as today, recordings
  without `reconstruction` decode exactly as before, and their replay outcome
  is exactly today's stored-frame verification.
- Readers of the current generation (the pre-ADR Python codec) reject unknown
  envelope members with a structured `RecordingError`. Older readers
  therefore cannot consume reconstructable recordings. This is an accepted,
  bounded incompatibility — the failing reader reports a stable structured
  error, not corruption — and it is resolved by shipping the updated codec in
  the same release in both realizations (parity obligation, AVUI-TEST-035).
- Header additions, all optional and additive: the top-level `reconstruction`
  member, plus an optional `header.determinism` object
  (`{"wall_clock_observed": bool}`) defined in §5. Apart from these two, the
  `header` member's closed key set (`implementation`, `configuration_digest`,
  `application`, `clock`) is unchanged.

### 4. Secrets, redaction, and non-reconstructable placeholders

- Every captured stream, including the embedded document, passes the shared
  redaction filter (AVUI-SER-022; policy owned by [file 14, §15.2.4]) before
  write. This is existing behavior for streams and extends to the document.
- `${secret:…}` references and `secret`-classified values are replaced by
  **inert placeholder markers** before embedding; a recording never stores and
  never resolves a secret value, and replay never contacts a secret provider
  (offline rule, §2). Placeholders are plain JSON strings/objects that
  validate against the application schema; the reconstructed application
  renders them literally.
- Consequence, stated honestly rather than hidden: when `reconstruction.redacted`
  is true, the reconstructed application differs from the origin (a redacted
  credential field shows its placeholder). Replay is still *faithful to the
  recorded frames* — those frames were themselves rendered from redacted
  material at record time — so SER-023 equality is unaffected; what is
  reduced is *interpretability* of the reconstructed view state. The replay
  metadata reports `redacted: true` so consumers know.
- A configuration that cannot be redacted into a schema-valid document
  (for example a secret-classified structural value) makes the recording
  non-reconstructable: the recorder emits `kind: "none"`, marks
  `redaction.applied`, and continues capturing streams. Recording is never
  failed by redaction.

### 5. Replay execution semantics (fake clock, ordering, side effects)

- **One total order.** Input events, provider samples, capability entries, and
  clock ticks all carry positions in the application sequence domain
  ([file 03, §4.5]: one shared monotonic order for queue messages, events,
  diagnostics, record/replay, and audit). Replay reconstructs the recorded
  interleaving by merging all stream entries on their recorded positions and
  feeding them through the ordinary runtime queue in that order. Recorded
  positions establish relative order; the replay host renumbers into its own
  sequence domain and MUST NOT require the recorded absolute values to recur.
- **Fake clock.** The scheduler runs on the fake clock of [file 03, §4.4];
  virtual time advances exactly to the recorded tick values, never beyond,
  and never on wall time. The clock and display streams stay aligned (strict
  monotonicity, 1:1 per frame) exactly as the current codec already enforces.
- **Late records.** Streams may legitimately end at different lengths
  (samples delivered after the last frame). Replay consumes what is recorded;
  entries with no consuming frame are harmless. Capture after finalization is
  rejected (existing rule); there is no "late append" path.
- **Malformed records.** Load-time validation is strict and whole-file: any
  malformed, unknown, out-of-order, or digest-mismatching element rejects the
  entire recording with a stable structured error naming the offending stream
  and position (existing codec behavior, retained; errors ride the common
  structured-error contract of B00/E1). Replay never partially trusts a
  recording.
- **Snapshots.** Replay runs with persistence fully disabled: no snapshot
  load, no snapshot write, no state directory, no lock, no audit writes —
  replay's only output is its report (and terminal bytes in interactive
  mode). `persistence_seed_applied: true` recordings report the partial-
  reconstruction caveat of §2 in metadata instead of loading anything.
- **Agent protocol messages (SER-025/026).** The `protocol` section of
  [file 10, §11.8.2] rides in the same envelope, one section per agent session
  keyed by session ID, sharing header, redaction, bounds, and integrity.
  Protocol replay preserves recorded ordering exactly (sequence numbers, not
  re-timing), resolves approval decisions from the recording without
  prompting, and replays destructive side effects (`command.invoke`,
  `input.inject`, `fs.write`-backed operations, `snapshot.restore`,
  `lifecycle.control`) as **verified stubs**: the recorded result is asserted
  against the closed catalog result schemas ([file 10, Table 11.5]) and never
  re-executed. Live re-execution exists only behind the explicit opt-in flag
  recorded in the replay metadata, and it never covers command providers,
  which the next bullet stubs regardless.
- **Command providers and external effects.** During *record* the application
  runs live (command providers execute, subject to all normal trust/capability
  rules) and their output envelopes are captured as provider samples. During
  *replay* no declared command, process, network, or plugin action executes:
  command providers do not start, and their contributions come from the
  recorded provider stream. There is no opt-in that re-executes application
  providers; the protocol-level opt-in above is scoped to the file 10 control
  operations only.
- **Nondeterministic sources.** The runtime host already isolates wall-clock
  and scheduler time; the contract adds one truthful marker: when the
  recorded run consumed a nondeterministic source the implementation can
  observe (wall-clock read exposed to application content), the recorder sets
  `header.determinism: {"wall_clock_observed": true}` (additive, optional).
  Such recordings replay honestly but may diverge at frames whose content
  depended on the source; verification replay reports the divergence per §6
  and the metadata retains the flag. Implementations that cannot observe the
  consumption do not set the flag and do not claim the guarantee — capability
  truth.

### 6. Replay modes, trust posture, executable-content prohibition, failures

- **Modes.** `verification replay` (default; asserts frame equality, names the
  first divergent frame — AVUI-SER-023) and `interactive replay` (scrubs
  recorded frames on a live terminal for human inspection; produces no
  conformance verdict). A mode *selector* selects the verification strategy:
  `auto` (default — reconstruct when the recording carries a usable
  reconstruction section and the reader supports its embedded schema, else
  stored-frame), `stored` (always stored-frame), `reconstruct` (require
  reconstruction; a recording that cannot support it is a content failure).
- **Trust posture.** Replay *executes* the embedded document, so it inherits
  the `run` trust rules of [file 07, §8.4.3] / AVUI-CFG-026 for untrusted
  input: the embedded document starts at the `restricted` profile / inspect-
  only tooling stance; elevating to the document's declared profile requires
  an explicit, attributable `--trust` grant on the replay invocation, and the
  executable-artifact classification is displayed before execution exactly as
  for `run`. The recording's own header trust data is never a grant.
- **Executable-content prohibition.** A recording MUST NOT contain, and
  reconstruction MUST NOT load or execute: plugins or registry factories,
  custom serializers, custom YAML tags beyond the closed `!append` set,
  command/process executions, network access, or secret-provider resolution.
  The reconstructed application is built from built-in registries only. A
  document that would require any of these fails construction under the
  restricted posture and yields `reconstruction-unavailable` (never a silent
  weakening). This is security checked at the final action point: the
  prohibition is enforced at reconstruction start, not merely at record time.
- **Failure table** (verification replay outcomes; `mode` is the selected
  strategy, `reason` is a stable machine-readable code):

  | Condition | Outcome | `ok` | Exit code |
  |---|---|---|---|
  | Reconstructed replay, all frames match | `verified` (full SER-023) | true | 0 |
  | Reconstructed replay, frame N diverges | `diverged`, `first_divergent_frame: N` | false | 1 |
  | Stored-frame verification passes | `verified-stored` (reported as not a full SER-023 verification) | true | 0 |
  | Stored-frame verification, frame N mismatches | `diverged-stored`, names N | false | 1 |
  | Mode `reconstruct`, recording is `kind: "none"` or schema unsupported | `reconstruction-unavailable` | false | 1 |
  | Embedded document fails any validation/construction stage under the replay posture | `reconstruction-unavailable` with the loader's structured diagnostics (bounded) | false | 1 |
  | Recording malformed / digest mismatch / unknown member | `invalid-recording` (stable structured error, whole-file rejection) | false | 1 |
  | Recording unreadable (I/O) | usage/environment fault | false | 2 |
  | `--replay-mode` unknown, positional/flag mixing, document argument given | usage error (AVUI-CLI-003) | false | 2 |

  Failure reasons ride the common structured-error contract (B00/E1): stable
  codes, bounded sanitized context, no arbitrary exception text in reports.

### 7. Cross-runtime canonical fields and corpus

- **Canonical serialization.** The envelope is canonical JSON: UTF-8, sorted
  object keys, no insignificant whitespace, finite numbers only — the exact
  byte discipline the Python codec already implements and the C++ side must
  reproduce bit-for-bit. The integrity digest is `sha256:` over the canonical
  bytes of the document with `integrity.digest` zeroed (existing scheme,
  unchanged, now covering `reconstruction` automatically).
- **Canonical fields.** Both realizations emit and accept the identical
  header, `reconstruction`, stream-entry, and metadata shapes. Replay
  metadata (`avui.replay-metadata/v1`) gains the additive fields `mode`,
  `strategy` (`reconstructed`|`stored`), `reconstructable`, `redacted`,
  `determinism_wall_clock_observed`; record metadata
  (`avui.record-metadata/v1`) gains `reconstructable` and `redacted` for the
  embedded document. Metadata shapes are schema-versioned and identical
  across runtimes (AVUI-CLI-007).
- **Shared corpus.** Both test trees consume one checked-in recording corpus
  (byte-identical fixtures): (1) declarative happy path, reconstructable,
  replays verified; (2) secret-bearing document, `redacted: true` with
  placeholder placeholders and no recoverable secret anywhere in the bytes;
  (3) `kind: "none"` embedded-application recording, stored-mode verified;
  (4) truncated recording (clean truncation marker, stored-mode verified);
  (5) divergent recording (one altered stored frame, first divergent frame
  named); (6) malformed recording (digest mismatch) rejected with the stable
  error; (7) protocol-section recording with an approval decision and a
  destructive stub. Native parity: until the C++ recorder/replayer lands, the
  gap is declared in the native capability profile (AVUI-CPP-029), and the
  native side must still *decode* the corpus and reproduce the stored-frame
  verdicts as its first milestone.

### 8. Normative and schema changes required at integration (owned by I00)

1. `docs/specs/13-persistence-plugins-observability.md` §14.2.1: replace the
   header sentence with the extended header + optional `reconstruction`
   member; replace the "framed binary display-list segment" clause (see
   "Spec discrepancies observed", item 2) with the canonical-JSON envelope
   statement and defer framing to a future `avui.record/v2`; add
   reconstruction semantics
   (§§1–2, 4–6 above), ideally as one new requirement row
   **AVUI-SER-029** ("self-contained reconstruction"): *a recording of a
   declarative application MUST embed the canonical redacted normalized
   application document bound by the configuration digest, and verification
   replay MUST reconstruct the application through the ordinary loader and
   reproduce recorded display lists from newly produced frames, or report a
   defined non-reconstructable outcome.* Range check: SER-029 is the next
   free `AVUI-SER` number (027/028 are allocated).
2. `docs/specs/13-persistence-plugins-observability.md` Table 14.8: add
   AVUI-SER-029 (verification: replay-corpus round trip + schema validation
   test); annotate AVUI-SER-023's statement with the two-mode outcome of §6.
3. `docs/specs/07-declarative-cli.md` §8.6.2 Table 8.11: add
   `--replay-mode {auto,stored,reconstruct}` (single, `replay` only, default
   `auto`) and extend the `--trust` row's command list with `replay`;
   §8.6.1: extend the record/replay contract sentence with the mode selector
   and the untrusted-input posture of §6; optionally extend AVUI-CLI-010 or
   add an AVUI-CLI row for exit codes/modes.
4. `docs/specs/16-appendices.md`: add **Schema 17.7 — `avui.record/v1`
   reference skeleton** (envelope, header, `reconstruction`, streams,
   redaction, truncation, integrity; protocol section per [file 10, §11.8.2]).
   Today no record schema exists anywhere (see "Spec discrepancies observed",
   item 1).
5. `schemas/avui.record.v1.schema.json`: new generated JSON Schema artifact
   plus the two metadata shapes (`avui.record-metadata/v1`,
   `avui.replay-metadata/v1`) currently undocumented (see "Spec discrepancies observed", item 3);
   mirrors under `python/avui/schemas/` and the generator script entry.
6. `python/avui/api_surface.json`: any newly public recording/replay exports
   from the implementation change set.
7. `docs/progress_matrix.md` AVUI-SER-023 row and `AGENTS_CONTEXT.md`
   statements describing SER-023 as partial.

## Affected canonical requirement IDs

- AVUI-SER-021 (envelope/header): satisfied as specified, extended by the
  optional `reconstruction` member and optional `header.determinism`; the
  configuration digest becomes a verifiable binding to the embedded document.
- AVUI-SER-022 (redaction): satisfied; extended to the embedded document and
  to placeholder semantics for non-reconstructable configurations.
- AVUI-SER-023 (verification replay): gains the reconstruction semantics of
  §§1–2 and the two-mode outcome table of §6; a clarifying annotation in its
  normative statement is listed for I00.
- AVUI-SER-024 (bounds/metadata): unchanged mechanics; record/replay metadata
  gain additive fields.
- AVUI-SER-025/026 (protocol record/replay): storage and replay obligations
  restated in §5; no semantic change.
- **AVUI-SER-029 (proposed new)** — self-contained reconstruction, normative
  statement quoted in §8; next free `AVUI-SER` number (027/028 allocated).
- AVUI-CLI-010 / AVUI-CLI-003 / AVUI-CLI-007 (CLI surface, exit codes,
  machine-readable metadata): mode selector, `--trust` on replay, and additive
  metadata fields listed for I00.
- AVUI-CFG-002/026/028 and AVUI-CFG-012 (trust posture, non-execution,
  schema versioning): applied to replay unmodified.
- AVUI-TEST-035 (parity): both realizations must ship the updated codec and
  pass the shared corpus in the same change set.
- AVUI-CPP-029 (declared capability differences): carries the native gap
  declaration until the C++ recorder/replayer lands.

## Affected chapter files

- `docs/specs/13-persistence-plugins-observability.md` §14.2.1 and Table 14.8
  (primary owner; edits enumerated in §8, items 1–2).
- `docs/specs/07-declarative-cli.md` §8.6.1, Table 8.10, Table 8.11
  (CLI surface; §8, item 3).
- `docs/specs/16-appendices.md` (new Schema 17.7 skeleton; §8, item 4).
- `schemas/avui.record.v1.schema.json` (new generated artifact) and the two
  metadata shapes; `python/avui/schemas/` mirrors; `docs/progress_matrix.md`
  and `AGENTS_CONTEXT.md` status statements — all integrator-owned (§8,
  items 5–7).

## Alternatives considered

- **Do nothing beyond stored-frame verification** (declare SER-023 satisfied
  by stored-frame equality): rejected — it does not feed recorded inputs,
  samples, or clock values through a runtime, so it verifies storage, not the
  deterministic-runtime conformance the requirement names; the grouped
  progress row would stay honestly Partial forever.
- **Artifact bundle** and **resolver-addressed artifact**: rejected per §2
  (single-file bug-report property; offline rule).
- **Embed the raw source YAML instead of the normalized document**: rejected —
  the normalized canonical document is what the loader actually consumed, is
  already validation-shaped, and avoids re-running include expansion and
  interpolation on the replaying machine (which would re-open ambient file
  access). Raw text also has no stable canonical serialization for digests.
- **Bump the envelope to `avui.record/v2`** for the additive field: rejected —
  the addition is optional and backward-readable; a major bump would orphan
  every existing fixture for no semantic break. The versioning policy of
  AVUI-CFG-012 applied to this envelope: additive optional members are minor;
  framing/binary segments (v2 material) are major.
- **Make reconstruction mandatory for all recordings**: rejected — embedded
  applications have no document (capability truth), and redaction can make a
  document non-embeddable; both need a defined, truthful fallback.

## Compatibility impact

- Old recordings (no `reconstruction`): byte-valid, decode identically, replay
  identically (stored-frame). No fixture changes.
- New recordings (declarative, with `reconstruction`): rejected by the current
  pre-update reader with a stable structured error; both realizations ship the
  updated codec in the same release, restoring parity (AVUI-TEST-035).
- CLI: `avui replay PATH` gains one optional flag; default `auto` behavior for
  old recordings is byte-identical to today's outcomes and exit codes.
- No secret or trust weakening: replay adds a new *executing* consumer of
  embedded documents and therefore inherits `run`'s full trust pipeline
  (restricted default, explicit `--trust`, display-before-execute), plus the
  executable-content prohibition, which `run` does not even need.

## Migration impact

- Python: `python/avui/persistence/recording.py` — extend envelope
  encode/decode with the optional member, implement reconstruction replay over
  the existing declarative host construction, add the mode selector to the CLI
  layer, extend metadata dataclasses. Recording API gains nothing mandatory;
  declarative hosts pass their normalized document to the recorder.
- C++: first native milestone is decoding the shared corpus and reproducing
  stored-frame verdicts; reconstruction replay follows, sharing the wire
  contract above. Until then the gap is declared in the native capability
  profile.
- Fixture/tooling: none required for existing artifacts; the new corpus is
  additive.

## Spec discrepancies observed

1. **No recording schema exists anywhere, despite a "Schema validation test"
   verification method.** AVUI-SER-021 (Table 14.8) and AVUI-SER-025 name
   "Schema validation test" as a verification method, but no
   `avui.record/v1` schema artifact exists in `schemas/`, no reference
   skeleton exists in `docs/specs/16-appendices.md` (Schemas 17.1–17.6 cover
   app, snapshot, capability, selection, control, and audit only), and the
   metadata shapes emitted by the Python CLI (`avui.record-metadata/v1`,
   `avui.replay-metadata/v1`) are named in no normative document. Impact:
   SER-021/025 verification evidence cannot currently exist in the form the
   rows promise. Resolution: §8 items 4–5.
2. **The envelope prose promises a format the realization does not use.**
   §14.2.1 opens with "`avui.record/v1`, JSON with an optional framed binary
   display-list segment", but the implemented (and, per this ADR, retained)
   v1 envelope is a single canonical JSON document whose display stream is
   canonical `avui.display/v1` documents; no binary segment, framing, or
   chunking exists. Impact: a reader implementing the prose literally would
   reject every real recording. Resolution: correct the prose to the
   canonical-JSON envelope and defer framing/chunking to a future major
   revision (§8 item 1; "Bump to v2" alternative).
3. **Stored-frame verification is the only implemented replay, while
   AVUI-SER-023's statement describes full replay.** The progress matrix
   records this honestly (AVUI-SER-023 Partial), but the normative statement
   itself contains no notion of a fallback outcome, so a literal reading
   marks every current CLI replay run non-conformant. Impact: requirement
   text and evidence diverge until either the implementation or the statement
   moves. Resolution: this ADR's two-mode outcome table (§6) plus the SER-023
   annotation and new AVUI-SER-029 (§8 items 1–2).
4. **The CLI trust story for replay is unstated.** AVUI-CLI-010/[file 07,
   §8.6.1] fix the replay surface but say nothing about the trust stance under
   which replay operates, even though any reconstruction replay *executes* an
   application document. Today this is moot (nothing is reconstructed), but
   once §6 lands, replay must inherit AVUI-CFG-026's untrusted-input posture
   explicitly. Resolution: §8 item 3.

## Acceptance record

```text
Decision ID: D2 (self-contained recording/replay)
Proposal path/commit: docs/decisions/ADR-0003-recording-self-contained-replay.md (branch swarm/b00-D2, commit 6cc8227)
Accepted outcome: ACCEPTED as proposed, with the integration edits of its "Affected chapter files" section applied at batch integration.
Owner/reviewer and date: batch coordinator accepting as owner proxy, 2026-09-03 (swarm pack 06-owner-decisions process; subject to owner ratification review at the B00 batch gate).
Normative chapters/tables changed: listed in "Affected chapter files" (applied by the batch integrator).
Schemas/catalogs/corpora changed: listed in "Affected chapter files" (applied by the batch integrator).
Compatibility/migration impact: as stated in the proposal's Compatibility/Migration sections.
Dependent tasks unblocked: B02-R1…R4 recording/replay implementation
Rejected alternatives and why: as stated in the proposal's Alternatives section.
```
