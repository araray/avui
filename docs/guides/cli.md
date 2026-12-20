# CLI reference

[![Pick a runner by what you need](../assets/diagrams/cli.svg)](../assets/diagrams/cli.png)

The [Python parser](../../python/avui/cli.py) installs `avui`. The
[native dispatcher](../../cpp/apps/cli/) builds as `avui-run`.
Use the command names below after either executable unless marked otherwise.
The [golden-manifest tool](#golden-manifest-tool-avui-test-golden) is installed
by the Python package as a separate program.

### What changes when you redirect a stream

| Invocation | Interactive terminal | Pipe or redirected file with normal TERM | `TERM=dumb` |
|---|---|---|---|
| `run CONFIG` | Owns terminal and activates the document | Exit 2 when acquisition requires a TTY | One plain frame |
| `run CONFIG --render-once` | One static frame | One static frame | One static frame |
| `run CONFIG --safe-mode` | Recovery report | Recovery report | Recovery report |
| Python `record CONFIG PATH` | Live recording | Headless recording | Headless recording |
| Native `record CONFIG PATH` | Headless recording | Headless recording | Headless recording |
| `replay PATH` | Verify | Verify | Verify |

Use explicit modes in scripts. `--render-once` keeps the initial text of
a bound label. Recording `examples/hello.yaml` with input redirected captures
a sample from the static provider. These two outputs answer different
questions. See the [walkthrough](usage.md#headless-testing).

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
| `--fps N` | Request an integer target of 1–120 frames per second |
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
`--record` with `--render-once` or `--safe-mode`; the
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

### `avui explain-layout CONFIG [--view ID] [--widget SELECTOR]`

Try `avui explain-layout examples/declarative/farol.yaml --widget '.meter'`.
This selects the CPU, RAM and disk gauges. Ancestors remain in the
output to explain the layout. Filter JSON on `selected: true` to
count just the matches. The first view is the default. To measure the return button, run
`avui explain-layout examples/declarative/studio/travessia.yaml --view return --widget '#voltar'`. See the
[selector examples](yaml-gallery.md#select-widgets-by-tag) for compound
and descendant queries.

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

### `avui record CONFIG PATH [run options] [--force] [--format json]`

Both `record CONFIG PATH` and `run CONFIG --record PATH` select capture.
Choose a fresh path. `record --force` authorizes replacement. With an
existing file and no force, Python prompts on interactive streams and refuses
unattended replacement. The [record parser and overwrite gate](../../python/avui/cli_recording.py)
also check incompatible flags. Use a dedicated `record` invocation for
overwrite control.

- Python switches to headless capture if either stream is redirected or
  `TERM=dumb`. For a live keyboard trace, keep both streams attached.
- The shipped [native entry point](../../cpp/apps/cli/main.cpp) installs
  [the headless runner](../../cpp/src/cli/recording_adapter.cpp). An embedding
  host can install a different hook.
- Use `--fps 24` to record at a requested rate. `--fps 121` is a usage
  error in both engines. Replay consumes the recorded timeline. Supplying
  `--fps` to `run --replay` is rejected.
- Check counts, redaction, truncation and reconstruction metadata before
  distributing a recording. A one-frame capture can be valid without any
  input events.

[![Capture, store, reconstruct and compare a frame](../assets/diagrams/record.svg)](../assets/diagrams/record.png)

#### Keep agent traffic with a display recording

An instrumented adapter can hand an application recorder a completed
`ProtocolRecorder` for each MCP or AHP session. Collect the translated
requests, outcomes and approval decisions in the order they happened.
An AHP integration also records snapshots, accepted actions and
reconciliation. While both recorders are live, call
`capture_protocol` once per session. Use the same redaction policy for
each recorder. A session that still needs stronger filtering is refused
to avoid silently changing the payload commitments.

```python
# application_recorder and session_recorder were supplied by the host.
if not application_recorder.capture_protocol(session_recorder):
    raise RuntimeError("recording size limit reached")
application_recorder.finalize(path)
session = load_recording(path).protocol[session_recorder.header.session_id]
report = replay_protocol(session, hooks)
```

The equivalent C++ entry point is
`ApplicationRecorder::capture_protocol(const control::ProtocolRecorder&)`.
The outer recording reserves space for the whole verified session or
marks truncation. Decoders verify the outer digest, each embedded
digest, the application identity and the key under `protocol`.
Duplicate session IDs fail at capture. Earlier recordings with no
protocol section still load.

When exchanging recordings, upgrade readers first. Current writers keep
the `integrity` object and replace its digest with `sha256:` followed by
64 zeros while hashing the canonical document. Both readers also accept
older v1 files that omitted that object from the calculation. Readers
that only implement the older rule will reject a new recording. This
applies to the application envelope. Embedded protocol sessions keep
their independent verification rules.

Use [the complete replay example](../../python/tests/test_control_protocol_recording.py)
for the imports and the fresh dispatcher hooks. Ordinary display replay
validates the embedded data. Replaying an agent conversation requires
`replay_protocol` with hooks for the target application. It resolves
approvals from recorded decisions and verifies destructive results as
stubs by default. The live opt-in is explicit in the replay report.
Launching a YAML dashboard alone does not open a protocol peer.

### `avui replay PATH [--replay-mode {auto,stored,reconstruct}] [--interactive] [--trust STANCE] [--ascii] [--colors TIER] [--format {text,json}]`

Verify or scrub a recording without live sources. Exactly equivalent to
`avui run --replay PATH`. Modes:

- `auto` (default) — reconstruct when the recording carries a usable
  reconstruction section and the reader supports its schema, else verify
  stored frames;
- `stored` — always stored-frame verification;
- `reconstruct` — require reconstruction; an unsupported recording is a
  content failure (exit 1).

The recording format accepts unsigned 64-bit millisecond ticks. The
native replay scheduler uses a signed clock. If any tick exceeds
`9,223,372,036,854,775,807`, native reconstruction reports
`reconstruction-unavailable` before it starts the application.
Use `avui-run replay PATH --replay-mode stored` to verify the recorded
frames without scheduling those ticks.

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

### `avui profile --format json` (Python)

Print the runtime capability profile without acquiring the terminal.
Look for the backend list, bounded queues and the build identity. A local
source build can report a null identity. The native CLI rejects this
subcommand. For a document, inspect `capability_profile` in native
`inspect CONFIG --format json`. The option `--profile NAME` instead requests
a document profile and is subject to trust checks.

### `avui version [--format {text,json}]`

Print tool and artifact versions: the tool version, the three schema
identifiers, and the ABI status. Selected fields of `avui.version/v1` are shown below. Python also
reports build identity and release qualification information.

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

In the Python parser, `validate`, `run` and `record` accept the
loading options below. `inspect` accepts `--set`, `--no-shell`, `--plugin-path`
and output/logging options. `explain-layout` takes its own `--widget` selector.
For `reload` use the endpoint and admission flags in its own section.
A flag supported by one document command may be a usage error on another.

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
