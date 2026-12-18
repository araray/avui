# CLI reference

The complete command-line surface of the three standalone entry points:

- **`avui`** — the AVUI/Python console script (`avui.cli:main`). Full
  command set.
- **`avui-run`** — the AVUI/C++ native runner (build path
  `build/cpp/avui-run`). The same stable command set, plus
  `reset-terminal`; the flag-style legacy spellings (`run CONFIG
  --explain-layout`, `--doctor`) are also accepted.
- **`avui-test-golden`** — the golden-manifest tool
  (`avui.testing.golden:main`), the explicit update flow for the
  shared display-list corpus (AVUI-TEST-046/047); documented in its
  own section below.

The first two implement the same contract (specification `docs/specs/
07-declarative-cli.md`, Tables 8.10–8.11): the same commands, the same
flag spellings, the same exit codes, and the same JSON shapes. Differences
are noted below. The two optional tooling commands (`theme preview`,
`avui new`) are `optional-capability` and not implemented in this tree —
invoking either exits 2.

## Exit codes

Exit codes are a stable contract scripts can rely on:

| Code | Meaning | Examples |
|---|---|---|
| `0` | Success | valid document; verified replay; applied reload |
| `1` | Content failure | validation errors; refused reload delta; diverged / `diverged-stored` / `reconstruction-unavailable` replay outcome; migration producing an invalid target |
| `2` | Usage or environment fault | unknown command or option; missing/malformed arguments; unreadable config; unopenable `--log` target; invalid `--log-level`; `--plugin-path` hygiene violation; missing reload endpoint; refused overwrite of an existing recording; mixing `--record` and `--replay` in one invocation; optional command absent |

## Global flags (every command)

| Flag | Effect |
|---|---|
| `--log PATH` | Append diagnostic log lines to a bounded, sanitized sink (512-byte lines, 4096-line cap with one visible truncation marker). An unopenable target is an environment fault (exit 2) before any handler runs |
| `--log-level {debug,info,warning,error}` | Log threshold; validated even without `--log` |

## Commands

### `avui run [CONFIG] [flags]`

Validate the document through the full pipeline, then build and enter the
terminal UI. Refuses to start on any validation error. `CONFIG` may be
omitted only when `--replay PATH` is given.

Run flags (beyond the [document flags](#document-flags) below):

| Flag | Effect |
|---|---|
| `--render-once` | Print one plain-text frame to stdout and exit 0; no terminal acquired, providers not activated |
| `--safe-mode` | Print the static recovery summary (validity, application id, profile, classification, view/widget/provider/command/plugin counts); no execution, no terminal |
| `--strict-stdio` | Fail on stdout/stderr writes while the terminal is active |
| `--fps N` | Override target frame rate within backend bounds |
| `--theme NAME\|PATH` | Override the document's theme selection |
| `--state PATH` | Override the primary snapshot path (backup/lock derive from it) |
| `--no-persist` | Ignore and never write snapshot state |
| `--ascii` | Force ASCII glyphs and the 8-color tier |
| `--colors {auto,truecolor,256,16,8,mono}` | Override color-tier resolution |
| `--hardened-plugins` | Stricter plugin loading posture |
| `--crash-report PATH` | Read (in `--safe-mode`) a crash report from PATH for the recovery summary |
| `--export-diagnostics PATH` | In `--safe-mode`, write a diagnostics export to PATH |
| `--record PATH` | Record the display-list stream while running (see `record`) |
| `--replay PATH` | Replay a recording instead of loading a document (see `replay`) |

Incompatibilities are usage faults (exit 2): `--record` with `--replay`;
`--record` with `--render-once`/`--safe-mode` or `TERM=dumb`; the
crash-report/export-diagnostics flags outside `--safe-mode`; `--replay`
with any document-loading flag.

Without an explicit `--trust`, `run` starts from the `restricted` stance
and the `restricted` profile; `--profile` above restricted requires an
explicit `--trust` grant. On a fatal interactive failure the runner
restores the terminal first, then writes a crash report and prints its
path (see [`docs/crash_recovery.md`](../crash_recovery.md)).

`--format json` on `run` affects only the startup report and recording
metadata, not the UI.

### `avui validate CONFIG` (alias: `avui check CONFIG`)

Run the complete validation pipeline off-terminal under the
non-executing `inspect-only` posture. Prints per-diagnostic lines
(`file:line:column: severity CODE: message [object path]` plus
suggestions), then the classification (required/requested capabilities),
then the verdict. `--format json` emits:

```json
{
  "schema": "avui.validation/v1",
  "ok": true,
  "environment_error": false,
  "config": "examples/hello.yaml",
  "trust": "inspect-only",
  "classification": {
    "executable_artifact": true,
    "requested_capabilities": [],
    "required_capabilities": []
  },
  "diagnostics": [
    {
      "code": "AVC-SECURITY-FILE-PERMISSION",
      "location": {"column": 1, "file": "…/examples/hello.yaml", "line": 1},
      "message": "configuration file '…' is group- or world-writable",
      "object_path": "",
      "suggestion": "make the file owner-controlled before granting trust"
    }
  ]
}
```

Exit 0 clean, 1 validation errors, 2 usage/I-O faults.

### `avui inspect CONFIG`

Dump the resolved document: sections with kinds and sizes, every reference
with its resolution, the provider/model/binding graphs, per-node
provenance across includes, the effective profile and trust stance, the
construction plan, control enablement, and the current implementation
capability profile. JSON schema `avui.inspect/v1`. Never executes the
document.

### `avui explain-layout CONFIG [--widget SELECTOR]`

Emit the layout derivation: per-widget requested constraint, measured
size, arranged geometry, overflow decision, and provenance, for the whole
tree or one selector. `--format json` emits schema
`avui.layout-explanation/v1` (`view`, `viewport`, `epoch`, `pass`,
`settled`, `roots`). Text output is a table; JSON is per-root trees.
Selector errors exit 2; content errors exit 1.

### `avui doctor [--plugin-path PATH]`

Diagnose the environment read-only: terminal capabilities
(`avui.caps/v1`), backend availability, config/state path permissions and
health, persistence policy, plugin-path hygiene, and secret-provider
reachability, each with `[ok]`/`[warning]`/`[degraded]` status, details,
and remediation. JSON schema `avui.doctor/v1` with a `checks` array.
Never repairs anything. Exits 0 even when degraded (the report is the
product); exit 2 only for output faults.

### `avui record CONFIG PATH [--force] [--format {text,json}]`

Run the document interactively while capturing the deterministic recording
stream (display lists plus clock/input/provider/semantic streams) to PATH.
Exactly equivalent to `avui run CONFIG --record PATH`. Requires a real
terminal. `--force` confirms overwriting an existing target; without it an
existing PATH is refused (exit 2). On success the metadata is printed —
JSON (`recording_schema: avui.record/v1`, application identity,
configuration digest, `reconstructable`, `redaction_applied`, `truncated`,
stream counts) or the text summary with counts and the redaction line.

### `avui replay PATH [--replay-mode {auto,stored,reconstruct}] [--interactive] [--trust STANCE] [--ascii] [--colors TIER] [--format {text,json}]`

Verify or scrub a recording without live sources. Exactly equivalent to
`avui run --replay PATH`. Modes:

- `auto` (default) — reconstruct when the recording carries a usable
  reconstruction section and the reader supports its schema, else verify
  stored frames;
- `stored` — always stored-frame verification;
- `reconstruct` — require reconstruction; an unsupported recording is a
  content failure (exit 1).

Reconstruction replay *executes* the embedded application document, so it
inherits the `run` trust pipeline: the embedded document starts
restricted/inspect-only and elevates only with an explicit `--trust`
grant; the executable-artifact classification is displayed before
execution. Verification outcomes are a closed set: exit 0 for `verified`,
1 for `diverged`, `diverged-stored`, or `reconstruction-unavailable`, 2
for usage/environment faults. JSON schema `avui.replay-metadata/v1`
(`ok`, `outcome`, `frames_verified`, `first_divergent_frame`, `mode`,
`reconstructable`, plus the embedded `avui.record/v1` recording metadata).
`--interactive` opens frame-scrubbing playback.

### `avui reload CONFIG [--control ENDPOINT] [--allow-provider-restart] [--allow-view-rebuild] [--format {text,json}]`

Validate the new document locally (full pipeline, before any
transmission), then send a `config.reload` request to a *running instance*
through the explicitly configured control endpoint only — there is no
ambient instance discovery. The instance computes and classifies the delta
server-side and reports accepted and rejected changes separately. Exits:
0 applied; 1 local validation failure or rejected delta (instance
unmodified); 2 usage/environment fault (missing endpoint, refused
connection, malformed response, timeout). `--allow-provider-restart` and
`--allow-view-rebuild` admit those delta classes (default refused; no flag
admits `restart-required`). JSON schema
`avui.control.config.reload/v1`. Note: in the standalone CLI the command
fails closed at connect time unless a production reload transport is
installed by host wiring — endpoint serving is a host integration, not a
standalone CLI capability.

### `avui config normalize CONFIG [--out PATH] [--format {text,json}]`

Emit the canonical form of the document (sorted keys, normalized values).
JSON is the default output; `--format text` emits canonical YAML. Writes
to stdout, or atomically to `--out PATH` (which must differ from CONFIG).
Validation failures propagate with their diagnostics on stderr.

### `avui config migrate CONFIG --to TARGET [--out PATH] [--dry-run] [--report PATH] [--force] [--format {text,json}]`

Migrate a legacy AVUI/AVUI2 document to `--to avui.app/v1` (or `v1`).
Never mutates the source; writes a new file beside it by default
(`<name>.avui.yaml`) or to `--out PATH`; an existing destination is
refused unless `--force`. The generated document passes the current
ten-stage pipeline before it is published. `--dry-run` prints the document
to stdout and the report without writing. `--format json` emits the
`avui.migration-report/v1` report (`dialect`, `actions[]` with
code/confidence/`manual` flags, `applied_migrations`, `summary`,
`validation`). Manual-review actions mark what a human must map (for
example legacy color enums needing semantic theme mapping). See
[`docs/config_migration.md`](../config_migration.md).

### `avui schema [--kind {app,profiles,lints}] [--format {text,json}]`

Emit a published generated artifact: the application JSON Schema
(`--kind app`, the default — output is the schema document itself, schema
`avui.app/v1`), the profile capability matrix (`--kind profiles`,
`avui.profiles/v1`), or the lint catalog (`--kind lints`, `avui.lints/v1`).

### `avui version [--format {text,json}]`

Print tool and artifact versions: the tool version, the three schema
identifiers, and the ABI status. JSON schema `avui.version/v1`:

```json
{
  "schema": "avui.version/v1",
  "tool": {"name": "avui", "version": "0.0.0"},
  "artifacts": {
    "app": "avui.app/v1",
    "profiles": "avui.profiles/v1",
    "lints": "avui.lints/v1"
  },
  "abi": {"status": "not-published", "version": null}
}
```

### `avui-run reset-terminal` (C++ runner only)

Restore a terminal left raw, in the alternate screen, or without echo
after a crash or `SIGKILL`: reapplies sane termios and the backend's fixed
restoration sequence. Idempotent; exits 0 on success and 2 when neither
descriptor is a terminal. See [`docs/crash_recovery.md`](../crash_recovery.md).

## Document flags

Shared by the commands that load a document (`run`, `validate`/`check`,
`inspect`, `reload` where noted):

| Flag | Arity | Effect |
|---|---|---|
| `--set KEY=VALUE` | repeatable | Supply `${arg:}` interpolation values; values parse as JSON when they are valid JSON, else strings; dot-paths address document keys |
| `--no-shell` | boolean | Hard-refuse `shell: true` provider declarations at validation, regardless of trust |
| `--profile NAME` | single | Request a profile different from the document's declaration (subject to trust elevation) |
| `--trust {inspect-only,restricted,trusted}` | single | Record an explicit trust grant |
| `--strict` | boolean | Strict validation: unknown keys and semantic strictness become errors |
| `--plugin-path PATH` | repeatable | Directories searched for plugin references; each must exist, be a directory, and (on POSIX) be owner-controlled and not group/world-writable — violations exit 2 before any load |
| `--format {text,json}` | single | Select machine-readable output |

Flags override the document's `settings`; settings override defaults.

## Diagnostic codes

Validation diagnostics use stable `AVC-*` codes. The ones you will meet
first:

| Code | Meaning |
|---|---|
| `AVC-STRUCTURE-REQUIRED` / `AVC-STRUCTURE-UNKNOWN` | Missing required key / unknown key (unknown keys are errors under `--strict`) |
| `AVC-REGISTRY-TYPE` | Unregistered widget/provider/command type; the suggestion lists the registered set |
| `AVC-REGISTRY-PROFILE-DENIED` | Type or capability not allowlisted by the effective profile |
| `AVC-SECURITY-CAPABILITY` | Capability required by the document is not granted |
| `AVC-SECURITY-FILE-PERMISSION` | Configuration file (or an include) is group- or world-writable |
| `AVC-INTERPOLATION-UNRESOLVED` | `${arg:}` value missing and no default |

Errors are content failures (exit 1); warnings (for example the file
permission advisory) do not fail validation by themselves.

## Scripting recipes

```sh
# gate a document before deployment
avui validate app.yaml --format json > report.json

# one frame for a smoke test
avui run app.yaml --render-once | head -5

# what would this app construct, without executing it?
avui run app.yaml --safe-mode

# capture a rendering bug as a file
avui record app.yaml bug.rec
avui replay bug.rec --format json | jq .outcome

# canonicalize and migrate
avui config normalize app.yaml --out canonical.json
avui config migrate legacy.yaml --to avui.app/v1 --dry-run --format json

# environment triage
avui doctor --format json | jq '.status, [.checks[].id]'
```

## Golden-manifest tool (`avui-test-golden`)

The golden-corpus tool (`avui.testing.golden:main`, also
`python -m avui.testing.golden`) maintains the shared display-list
golden manifest (`avui.golden-manifest/v1`, committed at
`cpp/tests/golden/golden_manifest.json`; AVUI-TEST-046/047). It is
test tooling, not a document runner. Exit codes: 0 success, 1 manifest
or verification failure; usage faults exit 2.

| Invocation | Effect |
|---|---|
| `avui-test-golden check` | Verify every manifest digest, corpus coverage, and orphan goldens; prints one `FAIL` line per finding (exit 1) or the `golden manifest OK` summary (exit 0) |
| `avui-test-golden update [NAMES…]` | Record digest changes for the named goldens (default: the whole corpus) and emit the old/new review diffs |
| `--manifest PATH` | Manifest path (default: `AVUI_GOLDEN_MANIFEST`, then the committed location) |

The update flow is also reachable from inside the test suites without
the CLI: `AVUI_TEST_GOLDEN_UPDATE=1` opts in on the C++-shared
path, and the legacy `AVUI_UPDATE_GOLDEN=1` spelling stays accepted as
a deprecated alias for one release.

## Keyboard bindings

The complete chord grammar, binding layer order, framework default bindings (including `focus.next`/`focus.previous` on Tab/Shift+Tab), and the reserved emergency chords (F10/F12 per ADR-0009) live in the [keyboard & input guide](keyboard-input.md); the generated [command reference](../reference/command-reference.md) lists every command's default binding.
