# Troubleshooting

[![Reduce a failure to one boundary](../assets/diagrams/trouble.svg)](../assets/diagrams/trouble.png)

Start with `doctor`, then validation, then the runtime. Save a small
reproducing document before changing several options at once.

## Start here: `doctor`

```sh
avui doctor            # AVUI/Python
avui-run doctor        # AVUI/C++
avui doctor --format json | jq '.status, [.checks[] | {id, status}]'
```

`doctor` is read-only. It reports, per check, a status (`[ok]`,
`[warning]`, `[degraded]`, `[not-configured]`), machine details, and a
remediation line. The checks:

| Check | What it covers |
|---|---|
| `terminal.capabilities` | Resolved `avui.caps/v1` profile: color level, attributes, input protocol, size; whether stdin/stdout are terminals |
| `backend.availability` | Which backends are compiled in and usable in this environment |
| `paths.permissions` | Health of the config and state base directories (existence, ownership, writability) |
| `persistence.policy` | Snapshot bounds and private-storage policy |
| `plugins.hygiene` | `--plugin-path` directories (owner-controlled, not group/world-writable) |
| `secrets.reachability` | Whether a process-wide secret provider is configured for `${secret:...}` references |

A `degraded` overall status is a report, not a failure — the command exits
0. Common findings and what they mean:

- *"standard input and output are not both terminal devices"* — you are
  on pipes or in CI. Interactive `run` will refuse; use `--render-once`
  for plain text or the headless backend in tests.
- *"only the headless backend is currently usable"* with the ANSI/VT
  backend listed `usable: false` — same cause, or the build compiled the
  backend out (`AVUI_BUILD_ANSI_VT=OFF`).
- Unhealthy state-path entries — fix ownership/permissions of the base
  directory (see [State and crash-report locations](#state-and-crash-report-locations));
  runs continue in the meantime.

## Validation failures

`validate` (alias `check`) prints one line per diagnostic with a stable
code, location, and object path, then the classification and verdict:

```text
app.yaml:4:21: error AVC-STRUCTURE-REQUIRED: required key 'id' is missing [/views/main/children/0]
  suggestion: add 'id'
app.yaml:4:28: error AVC-REGISTRY-TYPE: unregistered widget type 'nope' [/views/main/children/0/type]
  suggestion: registered types: agent-approval, agent-composer, …, tree-view
```

- **Read the suggestion lines** — registry and capability diagnostics list
  the exact allowed set.
- **Unknown keys** are errors under the default `unknown_keys: error`
  policy; `--strict` requests the stricter structural/semantic pass.
- **`AVC-SECURITY-FILE-PERMISSION`** (file group- or world-writable) is a
  warning that does not fail validation by itself, but trust granting
  requires an owner-controlled file: `chmod 600 app.yaml` (and check
  include files and the containing directory chain).
- **`AVC-INTERPOLATION-UNRESOLVED`** — supply the missing value:
  `--set who=World`.
- **Capability/profile refusals** — the document's profile does not
  allowlist what it declares, or you did not grant trust:
  `avui run app.yaml --trust trusted` (and prefer fixing the document —
  e.g. use an argv array instead of `shell: true`, which `--no-shell`
  hard-refuses regardless).

Use `avui inspect app.yaml` to see the resolved document — sections,
references with resolution status, graphs, and the provenance file/line
for every node across includes. `avui config normalize app.yaml` prints
the canonical form, which makes typos and mis-nested keys obvious.

## A provider runs but the table/list stays empty

Reproduced case: a `df` provider whose rows never appeared, while the same
command worked in a shell. Causes, in the order to check:

1. **YAML split your argument.** In a *flow* sequence, commas end scalars:

   ```yaml
   argv: [df, -h, --output=source,size,pcent,target]   # WRONG: six argv
                                                        # elements, df fails
   argv: [df, -h, "--output=source,size,pcent,target"] # right: quoted
   argv:                                                # right: block style
     - df
     - -h
     - --output=source,size,pcent,target
   ```

   The unquoted form passes `size`, `pcent`, `target` as separate
   arguments; the command fails and the surface keeps its empty state.
   Quote any argument containing commas, colons, or brackets, or use the
   block sequence form.

2. **The first sample has not fired yet.** Providers sample on their
   `interval`; a 10-second interval shows nothing for the first 10
   seconds. Use `interval: 2` while iterating.

3. **Parser/model key mismatch.** Parser `names` and model column `key`s
   are separate spellings; a typo in one leaves cells empty (the rows
   still appear). Print what the parser actually produces by running the
   command by hand and comparing fields to your `names:` list.

4. **The command failed.** Check `timeout` (the provider is bounded),
   `PATH` availability of the binary, and that you actually granted
   `--trust trusted` — under `restricted`, executable providers are
   refused at validation with a structured capability error, not silently
   skipped.

5. **You are in render-once.** `--render-once` never activates providers;
   live surfaces are intentionally empty there. Run interactively (or via
   `record`) to see feeds.

## Terminal left broken

If a crash or `SIGKILL` left the terminal raw, without echo, or stuck on
the alternate screen:

```sh
avui-run reset-terminal
```

Idempotent, takes no options, exits 2 (touching nothing) when neither
descriptor is a terminal. The runner normally restores the terminal
itself — restoration runs before any diagnostic or crash-report output —
with an emergency handler for fatal signals and a watchdog for teardowns
that never return; `reset-terminal` is the explicit repair for what those
cannot reach. Details: [`docs/crash_recovery.md`](../crash_recovery.md).

## Crash reports

On a fatal interactive failure the runner prints, *after* restoration:

```text
avui: fatal error; crash report: /home/you/.local/state/avui/com.example.app/com.example.app.crash.json
```

The report (`avui.crash/v1`) carries the application identity, lifecycle
state at failure, a sanitized exception chain, terminal profile, bounded
recent events, and retention policy. Feed it back into safe mode:

```sh
avui run app.yaml --safe-mode --crash-report STATE/com.example.app/com.example.app.crash.json \
  --export-diagnostics diagnostics.json
```

Expected validation failures (detected before terminal acquisition) do not
create crash reports — they are ordinary diagnostics.

## Run refuses to start / exits immediately

| Symptom | Cause and fix |
|---|---|
| *"input and output must both be terminals"* (exit 2) | Pipes/CI. Use `avui run app.yaml --render-once`, or the headless backend in tests |
| `TERM=dumb` | Not an error: the runtime automatically runs render-once plain-text mode |
| *"terminal reported an impossible zero size"* (exit 2, crash report written) | The terminal really returned 0 rows/columns (e.g. an unsized pseudo-terminal). Size the terminal (`stty rows 24 cols 80` inside the PTY) and retry |
| Interactive launch refused in a core-only build | The build set `AVUI_BUILD_ANSI_VT=OFF`; rebuild with it on for interactive use |
| Validation errors at startup | `run` executes the full pipeline first and refuses; fix the diagnostics from `validate` |

## Record and replay

- A successful recording with no keystrokes can be expected. Native
  `avui-run` captures headlessly. Python also does this with redirected
  streams or `TERM=dumb`. Keep both streams attached for interactive
  Python capture. Compare the frame, input and provider counters.
- Choose a new recording target on each automated run. Python can ask
  before overwriting on a terminal. In a script use `record --force`
  only when the old capture is disposable.
- A verification replay exiting 1 with `outcome: diverged` means the
  reconstructed or stored frames disagree with the recording — that is a
  rendering-regression signal, not a usage error; check
  `first_divergent_frame` in the JSON metadata.
- `replay --replay-mode reconstruct` on a recording without a usable
  reconstruction section is a content failure (exit 1); use `auto` or
  `stored`.
- Reconstruction replay executes the embedded document under the `run`
  trust pipeline — grant `--trust` explicitly if the document needs
  elevation.

## Reload cannot find or reach the instance

There is **no ambient instance discovery**. `reload` requires
`--control ENDPOINT` (or an endpoint recorded in the instance's state),
validates the document fully before transmitting, and fails closed (exit
2) when no transport is installed — the standalone CLI does not serve
control endpoints itself; that is host wiring. A rejected delta exits 1
and leaves the instance unmodified; the report separates accepted and
rejected changes.

## Logs

```sh
avui run app.yaml --trust trusted --log run.log --log-level debug
```

The log sink is bounded and sanitized (512-byte lines, 4096-line cap, one
truncation marker), never writes to stdout/stderr (safe while the
terminal is owned), and records command start/finish plus diagnostics:

```text
info command run started
info command run finished
```

An unopenable `--log` path or an invalid `--log-level` is an environment
fault (exit 2) before any handler runs.

## State and crash-report locations

Per the platform table both runtimes share:

| Platform | State root |
|---|---|
| Linux/BSD | `$XDG_STATE_HOME/avui/<app-id>/` (default `~/.local/state/avui/<app-id>/`) |
| macOS | `~/Library/Application Support/avui/<app-id>/` |
| Windows | `%LOCALAPPDATA%\avui\<app-id>\` |

Inside: `<app-id>.snapshot.json` (primary snapshot), `.bak` (backup),
`<app-id>.lock` (lock), and `<app-id>.crash.json` (crash reports).
Override the snapshot location per run with `--state PATH` or disable
persistence with `--no-persist`. If the directory is unhealthy, `doctor`
reports it under `paths.permissions` with remediation.

## Messages are English

CLI message catalogs are localized through the bundled i18n resource
(`avui.catalog.en.v1.json` today); with only the English catalog shipped,
output is English regardless of locale. Codes, exit statuses, and JSON
shapes are locale-independent and stable.

## Platform posture

Linux is the verified first-class platform. The Windows backend tiering
(VT-preferred, legacy Console fallback, hosted ConPTY) and the macOS
paths are implemented, but hosted-platform conformance execution is
deferred — see the truthful platform matrix in
[`docs/portability.md`](../portability.md) before relying on
platform-specific behavior.
