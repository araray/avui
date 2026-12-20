# Persistence, recording, and audit guide

[![A recording is a test input](../assets/diagrams/record.svg)](../assets/diagrams/record.png)

This guide covers everything AVUI writes to disk besides configuration:
snapshots, exports, recordings, the time-travel debug buffer, and the
operator audit log.

Companion guides: [plugins.md](plugins.md) for the registry machinery that
declares persisted widget state, [observability.md](observability.md) for the
diagnostics surfaces, [security.md](security.md) for the trust and redaction
model, and [migration.md](migration.md) for legacy-document conversion.

## The persistence families at a glance

| Family | What it is | Schema | Bounded by |
| --- | --- | --- | --- |
| Snapshot | Machine state carried across restarts, opt-in per field | `avui.snapshot/v1` | 16 MiB ceiling (default), 5 s write interval (default) |
| Export | User-initiated model extraction to a file | none (format-specific) | streaming with backpressure; atomic write |
| Recording | Deterministic capture of a run (inputs, samples, clock, capabilities, display stream) | `avui.record/v1` | 256 MiB ceiling (default) with clean truncation |
| Protocol recording | Per-agent-session control traffic | `avui.protocol-record/v1` | 64 MiB default per session record |
| Audit log | Append-only, digest-chained record of consequential actions | `avui.auditlog/v1` (wrapping `avui.audit/v1`) | 10,000 records / 32 MiB (defaults) |

Snapshots are JSON only. YAML snapshots are neither produced nor accepted.

## Snapshots

### Declaring persistable fields

Nothing is persisted unless the configuration declares it under
`persistence.fields`. Each entry carries a key, type, default, and a
sensitivity class:

```yaml
schema: avui.app/v1
application: {name: Persistence Demo, id: com.example.d3-persist, profile: core}
models:
  rows:
    type: table
    key: id
    values:
      - {id: a, name: Alpha}
      - {id: b, name: Beta}
    columns:
      - {key: id, name: ID, type: string}
      - {key: name, name: Name, type: string}
persistence:
  fields:
    - {key: table-1.columns, type: column-widths, default: auto, sensitivity: public}
    - {key: table-1.selection_keys, type: array, default: [], sensitivity: sensitive}
views:
  main:
    children:
      - {type: table, id: table-1, model: model:rows, row_key: id, selection: multi_row}
commands:
  quit: {command: command:app.quit}
keymaps:
  - {key: Ctrl+X, command: command:quit}
```

The key spelling is `<stable-id>.<field-key>` and resolves the **longest
stable-ID prefix**, so stable IDs containing dots stay unambiguous. Snapshot
entries store the resolved stable ID and the object-local field key; runtime
selectors are resolved at capture time and structural paths are never
persisted. This is what keeps a snapshot loadable after a re-layout.

Sensitivity classes:

| Class | Rule |
| --- | --- |
| `public` | Persisted verbatim (counts, geometry, timestamps). |
| `internal` | Persisted verbatim; hidden from lower-trust inspection output. |
| `sensitive` | Persisted only after the configured secret-pattern redaction filters run; matched entries are excluded, never masked-with-recoverable-content. |
| `secret` | Never persisted in any form. A secret value reaching the serializer is a highest-severity defect. |

### The envelope

Running the document above with an explicit state file and quitting writes
`avui.snapshot/v1`:

```sh
avui run --state ~/.local/share/d3/demo.snapshot.json persist.yaml
# ... quit with the application's quit key ...
```

The written file (reformatted; keys are sorted canonically):

```json
{
  "$schema": "avui.snapshot/v1",
  "app": "com.example.d3-persist",
  "app_version": "0.0.0",
  "created_ms": 1790490910333,
  "integrity": {
    "algorithm": "sha256",
    "digest": "sha256:afa0589f163598f83952849b7214b8cb7618d5a40cce81f301b1ac1b4601b305"
  },
  "sections": {
    "agent-session": {
      "fields": {"approvals": {"remembered": []}},
      "schema": "avui.session/v1",
      "version": 3
    },
    "widgets": {
      "fields": {"table-1": {"columns": "auto"}},
      "schema": "avui.widgets/v1",
      "version": 1
    }
  },
  "snapshot_id": "snap-1790490910333-1"
}
```

Contract highlights, all enforced by the loader before any value is applied:

- `app` must match the loading application; a mismatch rejects the snapshot.
- `integrity.digest` commits to the canonical serialization of everything
  except `integrity` itself, so corruption and truncation are detected first.
- Sections carry their own schema id and integer version. Section schemas
  register migration chains `v(n) → v(n+1)`; migrations run in memory at load
  time and the on-disk file is rewritten at the migrated version only on the
  next save. A section newer than the runtime supports is skipped with a
  diagnostic naming the section, its version, and the supported range — never
  partially applied.
- The agent/REPL profile rides as the `agent-session` section
  (`avui.session/v1`); custom-widget persisted state rides as a separate
  `widget-state` section (`avui.widget-state/v1`, one entry per widget keyed
  by stable ID, each `{type, state_version, state}`).

### Restore behavior

- Automatic startup restore is two-phase: builder-available values before
  tree construction, remaining values applied to mounted objects by stable ID
  before the first interactive frame is presented.
- A snapshot entry addressing an ID absent from the current tree (renamed
  widget, removed plugin) is ignored with a diagnostic naming the stale ID and
  section, counted through inspection tooling, and never blocks restore.
  Declared fields missing from the snapshot receive their declared defaults.
  A snapshot is therefore always safe to load against a newer configuration:
  worst case is defaults plus diagnostics, never a crash, never fabricated
  state.
- The explicit control-plane operations `snapshot.capture` and
  `snapshot.restore` reuse the same machinery for live use; restore validates
  and migrates first, then applies declared fields as one rollback-capable
  writer transaction.

### Storage mechanics

Default locations (`resolve_snapshot_paths`):

| Platform | Directory | Override honored |
| --- | --- | --- |
| Linux / XDG | `$XDG_STATE_HOME/avui/<app>/` (default `~/.local/state/avui/<app>/`) | `XDG_STATE_HOME` |
| macOS | `~/Library/Application Support/avui/<app>/` | — |
| Windows | `%LOCALAPPDATA%\avui\<app>\` | `LOCALAPPDATA` |

Within the directory: the primary snapshot is `<app>.snapshot.json`, the
last-known-good backup is `<app>.snapshot.json.bak`, and the advisory lock is
`<app>.lock`. An explicit `--state PATH` (or `persistence.path`) names the
primary file itself; its backup appends `.bak` and the lock stays `<app>.lock`
in the primary's parent directory.

Verified behaviors:

- Writes are atomic: temp file in the same directory, flush, fsync, rename,
  then a directory fsync. No reader ever observes a partial file.
- Before the rename, the previous primary is copied to `.bak`. If primary
  validation fails at load, the loader tries the backup, reports the fallback
  as a diagnostic, and treats failure of both as "no snapshot" (first-run
  defaults), never a startup crash.
- On POSIX, snapshot files are created mode `0600` and state directories
  `0700`. The audit subdirectory follows the same rule (verified: `drwx------`).
- A running instance holds the advisory lock. A second instance either runs
  with persistence disabled (`--no-persist`, the `disable` multi-instance
  policy, the default) or writes a per-instance file
  `<app>.snapshot.<instance-id>.json` (`persistence.multi_instance:
  per-instance`). Two writers never interleave on one file.
- Oversize handling: a serialization above the ceiling (default 16 MiB,
  minimum 1024 bytes) is not written — the serializer discards the temporary
  file, emits a diagnostic naming the serialized size and the ceiling, and
  leaves the previous primary and `.bak` untouched. Saves outside the
  guaranteed clean-exit write are coalesced trailing-edge under a minimum
  interval (default 5 s, minimum 1 s).
- `doctor` reports the whole policy in one block (abridged):

```
[ok] persistence.policy: snapshot bounds and private POSIX storage policy are available
  details: {"advisory_lock":true,"atomic_replace":true,"default_max_size_bytes":16777216,
            "default_write_interval_ms":5000,"disable_flag":"--no-persist",
            "last_known_good_backup":true,"minimum_max_size_bytes":1024,
            "minimum_write_interval_ms":1000,"private_directory_mode":"0700",
            "private_file_mode":"0600","schema":"avui.snapshot/v1",
            "state_override_flag":"--state"}
```

When the document enables a local control endpoint, the instance also writes
an `avui.instance/v1` record beside the lock (instance id, pid, start time,
endpoint path), atomically, removed at clean exit; `avui reload` uses it to
find the endpoint, and a crash-orphaned record is reported as stale, never
trusted.

## Export

Export is a distinct mechanism: explicit invocation, explicit destination, no
load or restore semantics. Six formats are supported (`csv`, `tsv`, `json`,
`jsonl`, `markdown`, `text`), each with per-format sanitization:

| Format | Rule |
| --- | --- |
| CSV / TSV | RFC 4180 record layout (CRLF separators, standard quoting) plus formula-injection sanitization: a cell beginning with `=`, `+`, `-`, `@` (or leading whitespace then one of those) is prefixed with a single quote. |
| JSON / JSONL | Secret-typed fields excluded; `sensitive` fields redacted per policy. |
| Markdown | Pipe/newline escaped per cell; same secret rules. |
| Text | Same secret rules. |

Verified end to end with the library service (the same path the
`model.export` control operation drives). The completion callback arrives
asynchronously on the bounded worker; wait for it before closing the
service, since `close()` cancels exports still in flight:

```python
import threading
from pathlib import Path
from avui.persistence.export import (
    ExportDataset, ExportFormat, ExportRequest, ExportScope, ExportService,
)

out = Path("report.csv")
done = threading.Event()
service = ExportService()

def completion(result):
    print(result.status, result.result.row_count if result.result else None)
    done.set()

service.start(
    ExportRequest(format=ExportFormat.CSV, destination=out,
                  scope=ExportScope.ALL, force=True),
    ExportDataset(records=({"id": "a", "note": "=SUM(B1:B9)"},
                           {"id": "b", "note": "plain"}),
                  columns=("id", "note")),
    correlation_id="export-1",
    completion=completion,
)
done.wait(10)
service.close()
```

Verified output: `completed 2`, and the file bytes
`b"id,note\r\na,'=SUM(B1:B9)\r\nb,plain\r\n"` — the formula cell is
quote-prefixed and records are CRLF-separated.

Two scopes are always explicit, never inferred: `export-what-I-see`
(`ExportScope.WHAT_I_SEE`, the visible projection — applied filters, sort,
column selection) and `export-all` (`ExportScope.ALL`, the full model). The
scope is recorded in the export's audit record. Writes are atomic (the same
temp-file/rename discipline as snapshots) and overwriting an existing
destination requires `force=True` (or `--force`-equivalent) or an interactive
confirmation; silent overwrite never happens. Execution is worker-side and
never blocks the UI writer.

## Record and replay

### Recording

Choose `avui record CONFIG PATH` or `avui run CONFIG --record PATH`.
The Python driver makes a headless recording when input or output is
redirected or `TERM=dumb`. With both streams attached it can capture live
keys. The native CLI installs a headless recorder. Keep capture separate
from `--render-once`, `--safe-mode` and `--replay`.

```sh
avui record examples/hello.yaml hello.rec.json --fps 24 </dev/null
avui replay hello.rec.json --format json
```

For this redirected fixture the text report includes one frame, zero
input events and one provider sample. Leave stdin attached and press
Ctrl+X in a Python live run to capture a different kind of session.
The commands below use `/tmp/hello.rec.json` as an illustrative path.

The `avui.record/v1` envelope is one canonical JSON document with a closed
top-level member set (`$schema`, `header`, `integrity`, `reconstruction`,
`redaction`, `streams`, `truncation`) capturing five streams — inputs,
providers, capabilities, clock, and the display-list stream (plus a semantic
snapshot stream aligned with frames). `header` records the implementation
name/version, a sha256 `configuration_digest`, the application identity, and
clock epoch metadata. The integrity digest covers the whole canonical
document with `integrity.digest` zeroed. Capture is bounded: the default
ceiling is 256 MiB (`truncation.size_limit: 268435456`) and reaching it
finalizes the file cleanly with a truncation marker rather than corrupting
it. Redaction runs on every stream before write; a recording never contains
recoverable secrets.

Overwrite protection: an existing target is refused unless `--force` is
passed (in non-interactive contexts) or confirmed interactively.

### Replay

```sh
$ avui replay /tmp/hello.rec.json
classification: executable
trust stance: restricted (no --trust grant)
replay: verified
recording: /tmp/hello.rec.json
frames verified: 1
outcome: verified
```

Replay has two modes selected by `--replay-mode`:

- `auto` (default): reconstruct when the recording carries a usable
  `reconstruction` section and the reader supports the embedded schema, else
  stored-frame verification.
- `stored`: always stored-frame verification — each recorded display frame is
  validated and re-rendered through the headless backend and compared to its
  stored snapshot; the outcome is reported as `verified-stored`, explicitly
  *not* a full verification.
- `reconstruct`: require reconstruction; a recording that cannot support it
  fails with `reconstruction-unavailable`.

Reconstruction (ADR-0003) means the replay rebuilds the application through
the ordinary declarative loader from the **canonical redacted normalized
`avui.app/v1` document embedded in the recording**, feeds the merged recorded
streams through the ordinary runtime queue and fake-clock scheduler, and
diffs each newly produced display list against the recorded stream.
`configuration_digest == sha256(canonical_json(document))` holds for every
`declarative` recording, making the digest a verifiable binding.
Reconstruction is offline by construction: no package resolution, no secret
providers, no snapshots, no plugins or registry factories, no command
execution, no network. Embedded/library applications record
`reconstruction.kind: "none"`; CLI replay of those is always stored-frame and
reports `reconstructable: false`.

Because reconstruction executes the embedded document, replay inherits the
`run` trust rules: the document starts at the `restricted` posture and
elevating requires an explicit, attributable grant:

```sh
$ avui replay --trust trusted /tmp/hello.rec.json
classification: executable
trust stance: trusted (--trust grant attributed to this invocation)
...
```

Replay runs with persistence fully disabled — no snapshot load or write, no
state directory, no lock, no audit writes; replay's only output is its report
(and terminal bytes in interactive mode). Command providers never start
during replay; their contributions come from the recorded provider stream.
Malformed, out-of-order, or digest-mismatching recordings reject the whole
file with a stable structured error naming the stream and position.
`--format json` emits the machine-readable report
(`avui.replay-metadata/v1`), including `outcome`, `frames_verified`,
`first_divergent_frame`, `reconstructable`, and the recording metadata.
`--interactive` scrubs frames on a live terminal instead of verifying, and
the `run`-spelling `avui run --replay PATH` is equivalent to the `replay`
command (verified: same verified outcome).

Cross-runtime parity (verified): a recording produced by the Python CLI
replays `verified` under the native runner, in both `reconstruct` and
`stored` modes:

```sh
$ ./build/cpp/avui-run replay /tmp/hello.rec.json   # recorded by the Python CLI
outcome: verified
```

The native [entry point](../../cpp/apps/cli/main.cpp) wires
`install_recording_runner` to `headless_recording_runner`. An embedding
host must install its own runner when using the dispatcher independently.
A missing-hook error is a clue to check host wiring. Verify the reverse
direction with the [paired recipe](usage.md#headless-testing).

### Time travel

The bounded in-memory time-travel buffer captures recent normalized input
events, provider deltas, scheduler ticks, and display frames. Defaults: 1024
events, 1024 provider deltas, 120 frames, each configurable downward
(`avui.observability.time_travel`). The buffer applies the same redaction
pipeline before entry, so enabling it never creates a shadow credential
store. Scrubbing moves a cursor through history — interactively in the debug
overlay, or headlessly (`scrub_backward`/`scrub_forward`/`scrub_to_seq`);
`evidence_window(n)` returns the n frames before the divergence for scenario
evidence, and `save(...)` finalizes the buffer into a valid `avui.record/v1`
envelope (round-tripped by the `TimeTravelSave` native tests).

## The operator audit log

The audit log records consequential local actions — commands invoked,
approvals, exports, process executions, file writes, configuration reloads —
as `avui.audit/v1` records stored in digest-chained JSONL segments under
`audit/` in the state directory. A trivial run creates the directory and lock
only; records appear when audited actions happen.

Verified layout after one appended record:

```
<state>/audit/audit.lock                     # 0 bytes, flock'd, 0600
<state>/audit/seg_00000000000000000001.jsonl # 0600
```

Segment structure (one JSON object per line, canonical compact JSON):

```json
{"segment":{"app":"demo","closed_ms":null,"opened_ms":1790489481243,
            "prevSegmentDigest":null,"schema":"avui.auditlog/v1",
            "segmentId":"seg_00000000000000000001"}}
{"offset":1,"prevRecordDigest":null,"record":{ "$schema":"avui.audit/v1", "...":"..." },
 "recordDigest":"sha256:…"}
{"segmentClose":{"closed_ms":1790489481251,"segmentDigest":"sha256:…",
                 "segmentId":"seg_00000000000000000001"}}
```

- Each record line wraps one audit record with a monotonic `offset` and a
  `recordDigest` chained through `prevRecordDigest`; each segment chains to
  the previous via `prevSegmentDigest`. This is tamper **evidence** — deletion
  or reordering is detectable — not tamper proofing.
- Retention is bounded: 10,000 records or 32 MiB total (defaults,
  configurable downward), segments rotate at 512 records or 4 MiB. When the
  bound is reached the oldest sealed segment is retired and an eviction
  record — itself an audit record — is written, so gaps are never silent.
- Redaction runs before write; `payloadDigest` commits to the pre-redaction
  payload without storing it. The closed event vocabulary (from
  `avui.control.audit`) covers session lifecycle, `capability.check`,
  approval events, `operation.invoke`/`operation.result`, `data.export`,
  `input.inject`, `snapshot.capture`/`restore`, `lifecycle.control`,
  `replay.marker`, and `config.reload`; local initiators use the reserved
  `internal` session identity.
- Segment numbering must be contiguous on recovery; a partial final line,
  unsafe path, or numbering gap is a structured `AuditStorageError`, never a
  silent resync.

The library surface is `AuditSegmentStore` (storage) fed by `AuditLog` (the
writer-owned bounded tail) and `LocalAuditProducers` (the local-action
producers); the same modules exist natively under `cpp/include/avui/
{control/audit.hpp,persistence/audit_storage.hpp}`.

## Protocol-traffic recording

The [control recorder](../../python/avui/control/recording.py) provides
`avui.protocol-record/v1`. It is a separate integration surface. Verify
that your host explicitly connects agent traffic and serializes the required
session section before relying on an ordinary CLI capture for MCP/AHP.
The control artifact carries the ordered control
envelope stream, approval requests and decisions, and AHP snapshots/actions/
reconciliation outcomes. Recordings share the redaction pipeline and
`payloadDigest` commitments of ordinary audit records; each session record is
byte-bounded (64 MiB default). Replay preserves ordering exactly, resolves
approvals from the recording instead of prompting, and replays
destructive side effects (`command.invoke`, `input.inject`, `fs.write`-backed
operations, `snapshot.restore`, `lifecycle.control`, `config.reload`) as
verified stubs whose recorded results are asserted against the catalog result
schemas; live re-execution happens only behind an explicit
`allow_live_destructive` opt-in that is recorded in the replay metadata.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Snapshot envelope / storage | `python/avui/persistence/{snapshot,storage}.py` | `cpp/include/avui/persistence/`, `cpp/src/persistence/` |
| Capture / restore / migrations | `python/avui/persistence/{capture,restore,migration,widget_state}.py` | same tree (`capture.hpp`, `restore.hpp`, `migration.hpp`) |
| Export | `python/avui/persistence/export.py` | `cpp/include/avui/persistence/export.hpp` |
| Recording / replay | `python/avui/persistence/recording.py`, `python/avui/cli_recording.py` | `cpp/include/avui/persistence/{recording,replay}.hpp`, `cpp/src/cli/recording_adapter.cpp` |
| Time travel | `python/avui/observability/time_travel.py` | `cpp/include/avui/observability/time_travel.hpp` |
| Audit records / storage | `python/avui/control/audit.py`, `python/avui/persistence/audit_storage.py` | `cpp/include/avui/{control/audit.hpp,persistence/audit_storage.hpp}` |
| Protocol recording | `python/avui/control/recording.py` | `cpp/include/avui/control/recording.hpp` |
| Crash reports | `python/avui/persistence/crash_report.py` | `cpp/include/avui/persistence/crash_report.hpp` |
