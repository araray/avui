# Migration guide: original AVUI and AVUI2

Migration moves legacy AVUI 1.x and AVUI2 documents onto the
`avui.app/v1` configuration schema while preserving user intent and data —
tags, show/hide, titles, component IDs, typed events, data sources, themes,
YAML descriptions stay recognizable — and explicitly *not* preserving
implementation accidents: legacy bugs, unsafe threading, direct curses
coupling, duplicate schemas, and ambiguous state are not compatibility
requirements. Everything below was executed against the current
implementation, including every command and output shown.

Companion guides: [security.md](security.md) for why shell-requiring
commands are quarantined rather than carried forward, [plugins.md](plugins.md)
for the registered-name mechanism that replaces serialized callables,
[persistence.md](persistence.md) for the snapshot/config separation that
replaces `save_layout` files.

## The migrator

```sh
avui config migrate <config> --to <target> [--out PATH] [--dry-run]
                     [--report PATH] [--force] [--format text|json]
```

`--to v1` is the supported target (`avui.app/v1`). The native runner has the
same command (`avui-run config migrate …`, verified against the same
fixtures with identical reports).

Input and output rules (all verified):

- `-` reads the legacy document from stdin; its provenance label is
  `<stdin>`. With stdin input and no `--out`, the migrated document is
  written to **stdout** (canonical YAML) and the human report to **stderr**,
  so the document stream stays clean for piping.
- With a file input, the default destination is `<stem>.avui.yaml` beside
  the input (`<stem>.avui.json` for JSON sources); `--out PATH` selects
  another new file. A `.json` destination selects JSON, any other suffix
  selects YAML.
- No-clobber: an existing destination is refused
  (`config migrate refuses to overwrite existing output: …`). `--force`
  relaxes the guard for the document and report destinations but **never**
  for the input file — overwriting the input is always refused.
- `--dry-run` runs the whole pipeline, including validation of the generated
  document, and publishes nothing.
- `--report PATH` writes the stable machine report
  (`avui.migration-report/v1`) with the same no-clobber rule; `--format
  json` prints it to stdout instead of the human summary.

The transformation is pure and inert: no command, plugin, or module of the
migrated document is ever executed, imported, or evaluated, and the
generated document passes the current ten-stage v1 validation pipeline
before it is published (the report shows `validation: valid`).

## The three recognized dialects

Dialect detection is automatic and reported in every output:

| Dialect id | Shape | Where the fixtures live |
| --- | --- | --- |
| `avui2-window-layout` | Serialized window layout: `class`, `state`, enum color names (`DEFAULT`, …) | `python/tests/fixtures/migration/avui2_window_layout.yaml` |
| `avui2-system-monitor` | Runnable monitor: `type`, nested `command` with `cmd` strings, raw color-pair numbers | `python/tests/fixtures/migration/avui2_system_monitor.yaml` |
| `avui1-legacy` | Original-AVUI documents: `save_layout` JSON and handler-bearing layouts | `tests/migration/fixtures/avui1_save_layout.json`, `avui1_serialized_callables.json` |

A document matching no dialect fails with
`config.migration_dialect_unknown` ("configuration does not match a
documented legacy dialect").

## Worked example 1 — AVUI2 window layout

```sh
$ avui config migrate avui2_window_layout.yaml --to v1 --out migrated.yaml --report report.json
migrated: avui2_window_layout.yaml -> migrated.yaml
dialect: avui2-window-layout
target: avui.app/v1
validation: valid
actions: 2 automatic, 4 manual
manual [medium] /components/0: absolute geometry was retained as extension metadata; the widget now participates in responsive Stack layout
manual [medium] /components/0: legacy enum/raw color values were retained as extension metadata and need semantic theme mapping
manual [medium] /components/0: monolithic legacy state/visibility was retained as extension metadata for orthogonal-state review
manual [medium] /: window geometry was retained as extension metadata and mapped to a responsive view
```

What happened mechanically: `LabelComponent` was mapped to the v1 widget
type `label` (reported as an automatic action); the window became a
responsive view; tags carried over; absolute geometry, enum colors, and the
monolithic state object were preserved as `x-avui2-*` extension keys on the
emitted widgets rather than being guessed into semantic equivalents. The
generated document records its provenance:

```yaml
application:
  id: local.avui2-migration
  metadata:
    legacy_dialect: avui2-window-layout
    legacy_source: avui2_window_layout.yaml
  name: Main Window
  profile: dashboard
schema: avui.app/v1
```

## Worked example 2 — AVUI2 system monitor and the unsafe quarantine

The system-monitor dialect embeds shell pipelines in component commands
(`bash -c 'mpstat 1 1 | awk …'`, `ps aux | head -20`). The migrator
recognizes the dialect, maps the widgets, and **quarantines** the commands:

```sh
$ avui config migrate avui2_system_monitor.yaml --to v1 --out mon.yaml --report mon-report.json
migrated: avui2_system_monitor.yaml -> mon.yaml
dialect: avui2-system-monitor
target: avui.app/v1
validation: valid
actions: 4 automatic, 9 manual
manual [high] /windows/0/components/1/command: shell-requiring command was quarantined: contains shell syntax
manual [high] /windows/0/components/2/command: shell-requiring command was quarantined: contains shell syntax
…
manual [medium] /windows/0/components/2: legacy index-based table cursor and selection were retained as extension data; restore them by stable row key after review
```

A quarantined command is **never carried forward as a live provider**. It is
retained, disabled, under an extension key with its reason:

```yaml
x-avui2-quarantined-command:
  cmd: ps aux | head -20
  enabled: false
  reason: contains shell syntax
  type: rows
```

To finish the migration, a human re-expresses each quarantined command as an
argv-form command provider (or deliberately declares `shell: true`, which
classifies the document as an executable artifact — see
[security.md](security.md)) and deletes the quarantine block. The
high-confidence `manual` marker in the report is the review worklist; the
migrator refuses to make this decision silently.

## Worked example 3 — original AVUI (`avui1-legacy`)

The original AVUI's serialized layouts map with more manual actions because
their concepts are further from v1:

```sh
$ avui config migrate avui1_save_layout.json --to v1 --out ops.yaml
dialect: avui1-legacy
validation: valid
actions: 1 automatic, 12 manual
manual [medium] /focus_order: example-managed focus list (status, actions) was removed; the centralized focus manager owns traversal and the order requires AC-05 review
manual [low] /windows/0/components/0: unknown serialized class 'StatusLine' was flagged for manual migration, retained as inert extension data, and never emitted as a placeholder (Table 16.16 save_layout row)
manual [medium] /windows/0/components/0/state: monolithic ComponentState fields (enabled, focused, visible) were retained as extension data; map them to orthogonal lifecycle/visibility/enablement/availability/focus dimensions after review
manual [medium] /windows/0/components/0: absolute component geometry was retained as extension data; the component requires manual migration and responsive layout review
```

Serialized callables are reported, never dropped and never serialized as
callables (verified on the `avui1_serialized_callables` fixture):

```
legacy.behavior.manual | serialized pickle/IPC handler reference 'pickle:v1:archive-export' is forbidden in avui.app/v1; …
legacy.behavior.manual | serialized handler reference 'app.actions:refresh_view' requires an arbitrary import; it was retained as …
legacy.behavior.manual | serialized handler reference 'app.actions:shutdown' requires an arbitrary import; …
```

The remediation is always the same: rewrite the handler as a registered name
resolved through a typed registry (see [plugins.md](plugins.md)) — a
document that would require arbitrary import fails v1 validation by
construction.

## The migration report

`--report PATH` (or `--format json`) emits `avui.migration-report/v1` with
keys `schema`, `source`, `output`, `dialect`, `target`, `ok`, `validation`,
`applied_migrations`, `summary`, `actions`. Each action carries a stable
`code` (`legacy.dialect.detected`, `legacy.widget.mapped`,
`legacy.geometry.responsive`, `legacy.style.manual`, `legacy.state.manual`,
`legacy.window.responsive`, `legacy.command.quarantined`,
`legacy.behavior.manual`, …), a confidence rating (`high`/`medium`/`low`),
the `object_path` it applies to, a bounded message, and the `manual` flag.
`summary` counts automatic vs. manual actions. Confidence is assigned per
mapping: mechanical renames and recognized widget classes are `high`;
geometry/state/style retention is `medium`; unknown serialized classes are
`low`.

## What maps to what

The normative mapping table (spec file 15, Table 16.16) in summary form:

| Legacy surface | v1 replacement | Migrator behavior |
| --- | --- | --- |
| `Avui()` | `Application()`; init no longer touches the terminal until `run` | mechanical rename; lifecycle note |
| `ScreenManager` singleton | `Application` + runtime; multiple headless apps possible | flagged; explicit instances suggested |
| `Window` | `View` / `Frame` / `Overlay` by role | role inferred where possible; else manual |
| `Component` base | `Widget` contract; no curses subwindow/thread/buffer in the base | subclass audit; manual for custom components |
| `add_window(dim_y, dim_x, pos_y, pos_x, *tags)` | `View`/`Frame`/positioned `Overlay`; `Point`/`Size` geometry | converted to layout wrappers; responsive recommended |
| `get_win_by_tag(tag)` | tag query or named selection set | live index serves it; stable IDs recommended |
| `wprint(y, x, text, *tags)` | model update or content property | manual action with target-widget suggestion |
| `show_win` / `hide_win` | group visibility operation / reactive property | focus-safe; hiding focus relocates deterministically |
| `move_win(tag, y, x)` | layout property or overlay placement | parent layout owns positioning; absolute is the escape hatch |
| `window_title(tag, title)` | `Frame.title` / view metadata | theme-controlled decoration |
| Tag lists in AVUI2 state files | `tags:` in `avui.app/v1`; snapshots carry declared fields only | config/snapshot separation enforced |
| Curses panel stacking | overlay stack + z-order on the virtual canvas | stacking-order review only |
| `finalize()` | context-managed, idempotent, exception-safe shutdown | mechanical; verify via AC-01 |
| `ComponentState` monolith | orthogonal lifecycle/visibility/enablement/availability/focus | per-dimension reads; ambiguous flagged |
| `Event`/`EventType` | immutable normalized event hierarchy | handler signatures migrated; unknown types flagged |
| `Channel` broadcast routing | typed pub/sub + targeted dispatch + focus manager | broadcast reviewed; focus substitutions manual |
| `DataSource`/`CommandDataSource` | `Provider`/process provider with lifecycle, cancellation, freshness | argv conversion; `shell: true` **quarantined** |
| Component-owned data thread | provider task + runtime queue + binding; no background render calls | thread usage manual; render-call sites rejected |
| `DefaultTheme` color pairs | semantic theme tokens | raw numbers mapped to semantic or literal values |
| Fixed `(position, size)` | layout constraints; absolute as documented escape hatch | responsive recommended per widget role |
| `save_layout` serialized class names | `avui.app/v1` config + `avui.snapshot/v1` state; stable registered type names | classes mapped; unknown flagged |
| Hard-coded `_get_component_class` | widget registry | custom classes become registered plugins or manual actions |
| Example-managed focus list | centralized focus manager | removed; order reviewed via AC-05 |
| Runner `setattr` binding | typed binding engine with validated paths | bindings rewritten; invalid paths manual |
| Serialized callables (pickle/IPC, `module:function`) | registered handler names via typed registries + allowlists | rejected with manual action; never auto-rewritten |

## Unsafe patterns that never come back

Migration tooling, shims, and migrated documents must not reintroduce the
unsafe legacy patterns (spec file 15, Table 16.17): widget-owned rendering
threads calling render from the background; broadcast events as a focus-
routing substitute; serialized callables; shell-by-default execution; direct
curses coupling in the object model. The v1 runtime rejects these by
construction — writer-identity assertions in debug/test builds, the typed
binding engine, the registry/allowlist mechanism, and shell gating
([security.md](security.md)).

## After migration: validate, don't just convert

A migrated application is validated, not merely converted. The minimum
workflow:

1. `avui validate migrated.avui.yaml` (or `--strict`) — the generated
   document already passed the pipeline during migration, but re-validate
   after every manual edit.
2. `avui inspect migrated.avui.yaml` — review sections, references, graphs,
   and provenance.
3. `avui run --render-once migrated.avui.yaml` — a headless frame check
   without terminal acquisition.
4. Review every `manual` action in the report — especially every
   `[high]`-confidence quarantine — before the first interactive run.
5. For state: legacy `save_layout` data belongs in `avui.snapshot/v1` state
   (see [persistence.md](persistence.md)), declared opt-in under
   `persistence.fields`, never in the configuration document.

The shared frozen corpus (`tests/migration/`, schema
`avui.migration-mapping.v1.json`) drives both runtimes' migrators with the
same fixtures and expected trees, so a mapping change fails both sides
unless changed as one set.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Dialect detection + mapping | `python/avui/config/migration.py` | `cpp/include/avui/config/migration.hpp` |
| CLI adapter | `python/avui/cli_migration.py` | `cpp/src/cli/migrate_command.cpp` |
| Scenario corpus runner | `python/avui/migration_scenarios.py` | `cpp/tests/` migration suites |
| Frozen corpus + schemas | `tests/migration/` (shared) | same |
