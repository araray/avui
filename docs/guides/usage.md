# Usage

[![A sample becomes a visible row](../assets/diagrams/data.svg)](../assets/diagrams/data.png)

Start with the [hello application](../../examples/hello.yaml) and
the [CLI manual](cli.md). Commands assume the repository root and a
Python environment containing `avui`.

For a complete screen built with configuration alone, use the
[YAML gallery](yaml-gallery.md). It follows a Linux measurement through
a provider, binding and gauge, then uses tags to find the gauge again.

## Running declarative applications

The unit of deployment for the runners is one `avui.app/v1` document
(YAML or JSON). Both runners accept it:

```sh
avui run examples/hello.yaml                      # AVUI/Python
build/cpp/avui-run run examples/hello.yaml        # AVUI/C++
```

Every `run` executes the full ten-stage validation pipeline first and
refuses to start on any validation error — there is no unvalidated
execution path. What happens after validation depends on the flags:

| You want | Flag | Behavior |
|---|---|---|
| The interactive UI | *(default)* | Terminal acquired only after validation; alternate screen, input decoding, providers active |
| One plain-text frame, no terminal | `--render-once` | Validates, builds the pipeline, prints a single frame to stdout, exits 0. Providers are not activated, so live surfaces render their empty/loading state |
| A static recovery summary | `--safe-mode` | Reports what would be constructed (application id, profile, classification, widget/provider/command/plugin counts); no terminal, no execution, no transports |
| Captured execution | `--record PATH` | Records the display-list stream while the app runs (see [Headless testing](#headless-testing)) |

A normal interactive session requires both input and output to be terminals.
Redirecting stdout under `TERM=xterm-256color` causes exit 2. Use an explicit
`--render-once` in scripts. With `TERM=dumb` alone, the ordinary runner
selects a plain frame automatically. Capture has its own headless path.

### Trust, profiles, and capabilities

A document declares a profile; execution requires capabilities that the
profile allowlists plus an explicit trust grant:

```sh
avui run examples/declarative/process_monitor.yaml --trust trusted
```

- Without `--trust`, `run` starts from the `restricted` stance: profiles
  above restricted are downgraded and executable content is refused.
- `--profile NAME` requests a different profile and itself requires an
  explicit `--trust` grant.
- `shell: true` provider declarations are refused at validation: every
  shipped profile denies the `process.shell` capability
  (`AVC-SECURITY-CAPABILITY`), and `--no-shell` adds its own hard refusal
  (`AVC-SECURITY-SHELL`) regardless of grants. Use the argv form.
- `avui validate CONFIG` classifies (`inert`/`executable`, required and
  requested capabilities) under the non-executing `inspect-only` posture.

### Overriding document settings

Flags override the document's `settings` section; settings override
defaults:

```sh
avui run examples/hello.yaml --trust trusted --fps 10 --colors 256 --ascii \
  --state /tmp/fs-state.json --no-persist
```

- `--fps N` — target frame rate within backend bounds.
- `--theme NAME|PATH` — override the document's theme selection: `NAME`
  resolves against a theme declared in the document's `themes:` section,
  otherwise the value is a theme file path.
- `--colors {auto,truecolor,256,16,8,mono}` — override color-tier
  resolution; `--ascii` forces ASCII glyphs and the 8-color tier.
- `--state PATH` — override the primary snapshot file (backup and lock
  names derive from it); `--no-persist` ignores and never writes snapshot
  state.
- `--strict-stdio` — fail on stdout/stderr writes while the terminal is
  active (raw-screen discipline for embedded hosts).

### Supplying document values

Documents interpolate values from closed grammars — `${cfg:...}` for
document configuration, `${arg:...}` for caller-supplied arguments,
`${secret:provider/path}` for point-of-use secret resolution. `--set`
feeds the `${arg:}` namespace (repeatable; dot-paths address document
keys):

```sh
avui validate greet.yaml                    # error: AVC-INTERPOLATION-UNRESOLVED ... argument 'who' ...
avui validate greet.yaml --set who=World    # valid
```

Interpolation is resolved and cycle-checked during validation, before any
construction, so a missing argument is a content failure (exit 1), not a
runtime surprise.

## Anatomy of a declarative document

The [getting-started](getting-started.md) sample shows the full shape.
The sections, in resolution order:

- `schema` — must be `avui.app/v1`; the document version pin.
- `application` — `name`, `id` (reverse-domain style), `profile`
  (`core`, `dashboard`, `agent-repl`, …), optional `version`.
- `providers` — named data producers. Kinds include `static`, `timer`,
  `command` (argv or shell, with `parser`, `interval`, `jitter`,
  `timeout`, `stale_after`, `max_output`), `command-stream`, `file`
  (read/tail), `system`, `channel`, `combined`, `test`. Command providers
  are executable content: they require `process.execute` and a trust
  grant, and `max_output`/queue bounds are mandatory-visible.
- `models` — named observable state: `scalar`, `object`, `keyed-list`,
  `table` (with `key`, typed `columns`, and `buffer:
  {capacity, eviction}`), `tree`, `selection`, and bounded streams.
- `bindings` — `id`, `source` (`provider:NAME` or `model:NAME`), `target`
  (`model:NAME` or `widget:ID.property`), plus `merge` (replace/upsert/
  append), `transform` (registered transform chain, e.g.
  `["value[0].percent"]`), `validate` (bounds), error policy, and
  delivery policy.
- `commands` — named semantic commands mapping to registered command IDs
  (`command:app.quit`, `table.sort`, …) or declaring handlers available
  through the registry.
- `keymaps` — `{key: Ctrl+X, command: command:quit}` entries binding
  normalized keys/chords to commands.
- `views` — named views; each is a widget tree of registered types with
  stable string IDs (`id`), layout containers (`stack`, `dock`, `split`,
  `flex`, `grid`, `frame`, `tabs`, `scroll-view`, `overlay`), and leaf
  widgets (`label`, `button`, `table`, `list-view`, `text-view`,
  `progress-bar`, `status-bar`, …). `focus` names the initial focus
  target.
- `settings` — runtime tuning the flags override (`target_fps`, …).

Three rules keep documents safe and checkable:

1. **Registered names only.** Widget/provider/command `type` values
   resolve through the registry; an unregistered type is a validation
   error listing the registered set (`AVC-REGISTRY-TYPE`). Documents
   never embed code.
2. **Stable IDs.** Widgets carry string IDs; bindings, keymaps, focus,
   snapshots, and tag operations address them by ID — never by tree
   position.
3. **Bounds are explicit.** Retention, output, and queue limits appear in
   the document itself; overflow behavior is named (`drop-oldest`, …).

Inspect a resolved document without executing it:

```sh
avui inspect examples/hello.yaml            # sections, references, graphs, provenance
avui explain-layout examples/hello.yaml     # per-widget layout derivation table
avui config normalize examples/hello.yaml   # canonical form (JSON by default)
```

`inspect` reports every section with kind and size, every reference
(`provider:greeting → widget:greeting.text`) with resolution status, the
provider/model/binding graph, and per-node provenance (which file and line
each node came from, across includes).

## Embedding AVUI

### Python

The curated surface is importable from `avui` directly:

```python
from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
```

The shape of an embedded application:

1. Construct an `Application` with a backend (inert — no terminal, no
   signal handlers, no global logging).
2. Build the widget tree, register providers, models, and bindings
   (`app.providers.add(...)`, `app.bind(source=..., target=...)`).
3. Start it explicitly (`await app.run_until_stopped()` or the synchronous
   wrapper when no loop is running) and stop it explicitly
   (`app.stop(reason=...)`).
4. Run everything that blocks or burns CPU off the writer — through the
   scoped workers (`app.workers.run_blocking`, `app.workers.run_cpu`) or
   by posting results back with the UI-thread adapters.

Use `await app.suspend_for(activity)` on the application loop when another
activity needs the terminal. AVUI releases the backend, runs the callable or
awaits the value it returns, then reacquires and repaints the existing
application. An asynchronous activity should release its resources on
cancellation. Stopping the application while the terminal is released
cancels the activity and finishes shutdown after its cleanup.

Working examples, in rough order of usefulness:

- `examples/python/provider_table_app.py` — provider + binding + table +
  headless frame.
- `examples/python/scoped_blocking_work.py`,
  `examples/python/scoped_cpu_work.py` — bounded thread/process workers
  off the writer (see also [`docs/python_workers.md`](../python_workers.md)).
- `examples/python/foreign_thread_updates.py` — posting results from a
  foreign thread onto the writer with weak targets and bounded queue
  admission.
- `examples/python/system_dashboard.py` — five system providers composed
  through real containers.
- `examples/python/tag_queries.py`, `examples/python/command_registry.py`,
  `examples/python/operations_palette.py`, `examples/python/view_lifecycle.py`
  — tags, commands, palette, view lifecycle.
- `examples/python/widget_worker_dashboard.py` — custom widget +
  qualified-name worker composition.

The package ships the PEP 561 `py.typed` marker. The internal typing gates
compare against a tracked baseline. Call the asynchronous entry point
when a loop is already running.

### C++

Link `avui_core` (rendering, widgets, runtime) and, for declarative
embedding, `avui_config`:

```cmake
find_package(AVUI CONFIG REQUIRED)
target_link_libraries(your_app PRIVATE AVUI::core AVUI::config)
```

`examples/cpp/headless_backend.cpp` shows the minimal transactional
headless frame against `avui_core`; `examples/cpp/declarative_host.cpp`
parses an in-memory application document and drives the embedded
declarative runtime host. Build them with the `AVUI_BUILD_EXAMPLES=ON`
default and run `build/cpp/avui-example-headless` /
`build/cpp/avui-example-declarative-host`.

The language-neutral rules are identical to Python's: one run loop, one
writer, post-to-UI for everything else, explicit start/stop, and
exception-safe terminal restoration owned by the runtime, not your code.

## Lifecycle and the single writer in practice

[Concepts](concepts.md) defines the eight-state application machine and
the single-writer invariant. As an application author the practical
translation is:

- **Start and stop are yours to call.** Construction is inert. Startup
  acquires the terminal behind the validation gate; shutdown cancels
  tasks and providers within grace, unmounts, and restores the terminal —
  idempotently for repeated stop requests.
- **Never touch widgets from your own threads.** Compute outside, then
  deliver through the runtime queue (`post_to_ui` in Python, the
  post-to-UI operation in C++) or through bindings on models the writer
  observes.
- **Cancellation is scoped.** Work started under a scope is cancelled
  with it; late completions are discarded or routed to the owning
  diagnostics, never applied to a torn-down UI.
- **Failures are contained at boundaries.** A failing provider or plugin
  surfaces as a structured diagnostic and degraded state, not a crash;
  fatal conditions still propagate so the runtime can restore the
  terminal first, then report (see
  [`docs/crash_recovery.md`](../crash_recovery.md)).
- **Suspension is a runtime operation.** Yielding the terminal to an
  editor or shell (managed suspension) restores canonical modes, pauses
  input/render, and resumes with a full-frame repair.

## Headless testing

Four mechanisms, cheapest first:

1. **Render-once** — `avui run CONFIG --render-once` prints one frame to
   stdout; assert on the text. No terminal needed; live surfaces are
   empty by design.
2. **Safe-mode** — `avui run CONFIG --safe-mode` asserts construction
   facts (validity, application id, counts) without executing anything.
3. **The headless backend in library tests** — construct an Application
   over `HeadlessBackend(HeadlessConfig(Size(w, h)))`, drive the virtual
   clock and scripted inputs, and assert on `backend.plain_text()`,
   styled runs, commit counters, or the semantic tree. This is how the
   framework's own suites test widgets deterministically.
4. **Record and replay.** Pick fresh filenames and run both directions.

   ```sh
   avui record examples/hello.yaml python.rec --fps 24 </dev/null
   build/cpp/avui-run replay python.rec --format json
   build/cpp/avui-run record examples/hello.yaml native.rec
   avui replay native.rec --format json
   ```

   Expect a one-frame headless capture for this fixture and successful
   verification in both directions. An interactive Python session can
   collect actual keys. The native executable installs a headless recorder.
   `stored` checks the saved stream. `reconstruct` requires a usable
   reconstruction section. `auto` can fall back to stored verification.
   Read the returned mode before claiming reconstruction. A content
   mismatch exits 1. See [persistence](persistence.md#record-and-replay).

## Backends and degradation

The backend mechanism set in this tree:

| Backend | Runtime | Role |
|---|---|---|
| Headless (in-memory) | both | Deterministic frames, tests, record/replay, render-once |
| Direct native ANSI/VT | both (POSIX) | Production interactive terminal path |
| curses (stdlib) | Python | POSIX interactive alternative with safe tty restoration |
| Windows tiered | both | VT-preferred, semantic legacy Console fallback, hosted-child ConPTY |
| ncurses (independent) | C++, optional (`AVUI_BACKEND_NCURSES`) | Terminfo-driven alternative, off by default |

Degradation rules, uniformly: **degrade, never hang, never crash.**

- Capability discovery (`avui.caps/v1`) resolves a conservative functional
  profile from `TERM`, `COLORTERM`, the bundled profile database, and
  bounded probes — unknown terminals degrade instead of failing.
- `NO_COLOR` collapses to monochrome with non-color state indicators kept
  distinguishable; `--colors` overrides discovery; `--ascii` forces the
  ASCII/8-color tier; non-UTF-8 locales degrade to ASCII-safe glyphs with
  consistent width math.
- Below-minimum sizes paint a "terminal too small" indicator and stay
  responsive; zero dimensions fail bounded with restoration, never hang.
- Tooling commands (`validate`, `inspect`, `doctor`, `config normalize`,
   `config migrate`, `explain-layout`) work fully on pipes.

The full matrix — including Windows/macOS execution posture — is
[`docs/portability.md`](../portability.md).

## Reference applications and where to look next

The [example index](../../examples/README.md) links the dashboards,
library programs and all thirteen [reference applications](../../examples/reference/).
The [component book](../reference/components.md) isolates one widget at
a time. [Sul](../../examples/sul/README.md) shows a custom cell renderer
in both languages. Use the [architecture map](architecture.md) to trace
an unexpected result back to the responsible subsystem.
