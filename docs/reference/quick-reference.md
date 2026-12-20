# AVUI quick reference

Use the two-sided card below as a desk reference. For details see the
[CLI guide](../guides/cli.md), the
[keyboard guide](../guides/keyboard-input.md), the
[configuration reference](config-reference.md), and the
[widget reference](widget-reference.md).

[![Run or inspect an application](../assets/diagrams/cli.svg)](../assets/diagrams/cli.png)

[Print the two-sided reference card](card/avui.pdf) · [35 built-in components](components.md)

[![Front of the reference card](card/front.svg)](card/front.png)

[![Back of the reference card](card/back.svg)](card/back.png)

## Commands

| Command | One-liner |
|---|---|
| `avui run app.yaml` | validate, build, enter the terminal UI |
| `avui run app.yaml --render-once` | one pipe-safe frame (no terminal acquired) |
| `avui run app.yaml --safe-mode` | static recovery summary, no runtime |
| `avui run app.yaml --trust trusted` | grant executable content (commands/plugins) |
| `avui validate app.yaml` | full validation pipeline, off-terminal (`check` = alias) |
| `avui inspect app.yaml` | resolved document: sections, references, provenance |
| `avui explain-layout app.yaml` | layout derivation (`--widget SELECTOR` to focus) |
| `avui config normalize app.yaml --out out.json` | canonical document form |
| `avui config migrate old.yaml --to avui.app/v1 --dry-run` | legacy migration preview |
| `avui record app.yaml tour.json` / `avui replay tour.json` | capture / verify a deterministic recording |
| `avui reload app.yaml --control ENDPOINT` | request a reload from a host with a configured transport |
| `avui profile --format json` | Python runtime capabilities, distinct from `--profile` |
| `avui doctor` | read-only environment diagnosis |
| `avui-run reset-terminal` | restore a corrupted terminal after a crash |
| `avui version` · `avui schema` | tool/artifact versions · published schemas |

Common output and logging flags include `--format {text,json}` · `--log PATH` ·
`--log-level {debug,info,warning,error}`.
Loading flags on validate/run include `--set KEY=VALUE` · `--no-shell` · `--profile NAME` ·
`--trust {inspect-only,restricted,trusted}` · `--plugin-path PATH` ·
`--strict`.

## Exit codes (stable contract)

| Code | Meaning |
|---|---|
| `0` | success |
| `1` | content failure (validation errors, refused reload, diverged replay, invalid migration target) |
| `2` | usage/environment fault (bad arguments, unreadable config, plugin-path hygiene, absent optional command) |

## Keyboard

| Key | Action |
|---|---|
| `Tab` / `Shift+Tab` | focus traversal (relocation order per ADR-0009) |
| `F10` | quit (`app.quit`, reserved) |
| `F12` | diagnostics (`app.diagnostics_dump`, reserved) |
| `Ctrl+C` once | interrupt the foreground scope with the default interrupt binding |
| `Ctrl+C` twice | request force-quit confirmation within the configured window (default 1 s) |
| `Ctrl+X` | quit in hello.yaml and examples that bind it |
| `Ctrl+N` / `Ctrl+P` | next / previous task (agent graph) |

Chords are keys, never raw escape sequences: terminals in degraded modes
still produce them. Keymaps are declarative (`keymaps:` in the document
or `command:` on a button).

## Document skeleton (`avui.app/v1`)

```yaml
schema: avui.app/v1
application: {name: …, id: …, profile: core|dashboard|agent-repl}
settings:     # target_fps, unknown_keys: error|warn|allow, approvals…
providers:    # command / command-stream / static / file / channel sources
models:       # table / stream / keyed-list / object buffers (bounded)
bindings:     # provider → widget paths, refresh windows, transforms
commands:     # semantic command registry
keymaps:      # key → command
views:
  main:
    focus: …
    children: [ {type: stack, children: [ … ]} ]
plugins:      # explicit paths, trusted stance required
persistence:  # opt-in fields, snapshots, remembered approvals
```

Validation is inert until `--trust` grants execution; `--render-once`
never starts providers.

## Widget quick picks

| Need | Widget |
|---|---|
| panels/borders/titles | `Frame` · `Stack` · `SplitPane` · `Dock` · `Grid` · `Flex` |
| text in/out | `Label` · `TextView` · `TextArea` · `TextInput` |
| collections | `Table` · `ListView` · `TreeView` (all virtualized + bounded) |
| feedback | `ProgressBar` · `StatusBar` · `NotificationCenter` |
| choice | `Checkbox` · `RadioGroup` · `Select` · `Toggle` · `Dialog` · `CommandPalette` |
| surfaces | `CanvasWidget` · `ScrollView` · `Tabs` · `Overlay` · `Menu` |
| agent | `AgentTranscript` · `AgentComposer` · `AgentApproval` · `AgentGraph` · `AgentToolInspector` · `AgentDiffView` |
| dev | `DevInspector` (nine views + telemetry lane) |

## Degradation ladder

truecolor → 256 → 16 → 8 → mono, decided per frame from terminal
capabilities; every color-distinguished state also has a non-color
indicator. Honored: `NO_COLOR` (any value), `CLICOLOR_FORCE=1`,
`TERM=dumb`, non-TTY pipes (render-once still works). Force a level:
`--colors mono`. [portability guide](../guides/portability.md)

## Environment knobs

| Knob | Effect |
|---|---|
| `NO_COLOR` | strip color from render-once output |
| `CLICOLOR_FORCE=1` | color even on pipes (both engines) |
| `AVUI_I18N_CATALOG` | explicit message-catalog path |
| `AVUI_UNICODE=icu` | native ICU tables (C++ build option) |
| `AVUI_AC11_NORMATIVE=1` | run the full soak acceptance scenario |

## Structured failures

Every public failure is an `avui.error/v1` record: `code` · `category` ·
`summary` · `detail` · `context` (bounded, redacted) · `traceId` ·
`retrySafe` · `remediation`. In JSON output look for `code` first; exit
code `2` + `cli.usage` means fix the invocation, `1` + the specific code
means fix the document.

## Diagnostics that tell the truth

`avui doctor` reports terminal capabilities, backend availability, path
permissions, plugin hygiene, secrets reachability — and, when the host
injects them, the runtime-diagnostics snapshot and the tag-telemetry
summary. Inspect `status` and each check's `remediations`. Both runners can
return 0 with a degraded report because the diagnostic command succeeded.
