# AVUI example catalog

[![A smiling record and an animated playlist](../docs/assets/animation/baile.gif)](sul/README.md)

Start with [Sul](sul/README.md) for interactive pixel art or the
[component manual](../docs/reference/components.md) for a single built-in
control. The manual shows the source beside each rendered specimen. All
commands below use the repository root. For the native consumers, install
a local CMake prefix using [the embedding guide](../docs/guides/embedding-cpp.md).

| Example | Python | C++ after building the consumer |
|---|---|---|
| Meadow and capivara | `python examples/sul/sul.py pampa --live` | `build/sul/sul pampa --live` |
| Record player | `python examples/sul/sul.py baile --live` | `build/sul/sul baile --live` |
| Space station | `python examples/sul/sul.py cosmos --live` | `build/sul/sul cosmos --live` |
| A single built-in control | `python examples/components/gallery.py checkbox` | `build/components/gallery checkbox` |
| All 35 registered widgets | `python examples/components/gallery.py all` | `build/components/gallery all` |

The first three commands use a 108 × 36 truecolor terminal. For a portable
content comparison, omit `--live` and set `--tick` and `--choice`. The
last two commands are headless. The [offline manual](../docs/reference/components.html)
has the corresponding color screenshots and a language switch.

## Showcase frame

![The built-in widgets assembled into a fleet view](../docs/assets/screens/showcase.png)

Follow [showcase.py](python/showcase.py) from the keyed table through
split panes, gauges, task dependencies and a patch review. Its data is
synthetic. Replacing the table's records is a smaller first edit than
changing the layout. For a single component, compare
[the table](../docs/reference/components.md#table) with
[the split pane](../docs/reference/components.md#split).

## Declarative gallery

[![Live instrument gauges around the Guaíba at sunset](../docs/assets/screens/farol.png)](../docs/guides/yaml-gallery.md)

For a guided tour, follow [four screens built entirely in YAML](../docs/guides/yaml-gallery.md).
The [one-widget screens](../docs/demos/yaml/) include their model fixtures
and a shared `.sample` tag for layout inspection.

| File | Live command sources | Composition demonstrated |
|---|---|---|
| [Farol](declarative/farol.yaml) | Bash, Linux procfs, GNU `df`, `free`, `ps` and `awk` | Three live gauges, a process table and a sunset built with labels |
| [Arco](declarative/studio/arco.yaml) | Offline festival programme | Two bar charts, a sparkline, Markdown, badges and numeric table cells · [screenshot](../docs/assets/screens/arco.png) |
| [Travessia](declarative/studio/travessia.yaml) | Local state only | Two views, a targeted form command and a shortcut conditional on focused tags |
| [Disco](declarative/studio/disco.yaml) | Local state only | A record sleeve, controls addressed by ID and a themed preview |
| [`hello.yaml`](hello.yaml) | static provider | Stack + two labels + Button |
| [`declarative/process_monitor.yaml`](declarative/process_monitor.yaml) | `ps`, `/proc/meminfo` reader, `who` | Dock + Split + Stack; process Table, memory ProgressBar, session ListView |
| [`declarative/disk_usage.yaml`](declarative/disk_usage.yaml) | `df`, `du`, `findmnt`, `statvfs` reader | Nested splits; two Tables, mount ListView, filesystem ProgressBar |
| [`declarative/git_activity.yaml`](declarative/git_activity.yaml) | `git log`, `git status`, `git branch` | Dock + Grid + Stack; two Tables, branch ListView, repository TreeView |
| [`declarative/environment_browser.yaml`](declarative/environment_browser.yaml) | `env`, `locale`, `uname`, PATH reader | Flex + Grid + Split; three Tables and ordered PATH ListView |
| [`declarative/user_accounts.yaml`](declarative/user_accounts.yaml) | `getent passwd`, `getent group`, `who` | Dock + Grid + Split; account/group Tables and session ListView |
| [`declarative/live_stream.yaml`](declarative/live_stream.yaml) | three concurrent finite Python JSONL streams | Pulso changes the text highlight from turquoise to coral at 80% load |
| [`declarative/morning_briefing.yaml`](declarative/morning_briefing.yaml) | `date`, `cal`, `uptime`, `who`, `free -b`, `/proc/meminfo` reader, `statvfs` reader | Dock + Split + Stack; today/sessions/memory Tables, calendar ListView, memory + disk ProgressBars, uptime Label binding |

The command dashboards in `declarative/*.yaml` have at least three independent
command providers, at least two provider-backed data surfaces, bounded command
execution and queues, and a nested layout. Together they exercise replace,
append, and upsert model merges; one-to-many provider fan-out; scalar path
extraction through a safe transform; stable keyed selection; streaming follow
mode; and table, list, tree, text, progress, status, and container widgets.

Run the starter without extra permissions:

```sh
build/cpp/avui-run run examples/hello.yaml --render-once
```

Command providers are executable application content, so gallery dashboards
need an explicit trusted grant. Inspect the argv arrays first. Farol
explicitly invokes Bash even though the provider wrapper sets `shell: false`.
The following commands start live sessions.

```sh
build/cpp/avui-run run examples/declarative/farol.yaml --trust trusted --theme sul --colors truecolor --no-persist
build/cpp/avui-run run examples/declarative/process_monitor.yaml --trust trusted
build/cpp/avui-run run examples/declarative/live_stream.yaml --trust trusted
```

An installed Python runner uses the same application files:

```sh
avui run examples/declarative/disk_usage.yaml --trust trusted
```

Inspect a layout without executing its provider:

```sh
build/cpp/avui-run explain-layout examples/declarative/git_activity.yaml \
  --format json
```

Validate an executable dashboard and print its static recovery summary without
constructing the runtime or starting providers, commands, plugins, transports,
or a terminal backend:

```sh
build/cpp/avui-run run examples/declarative/process_monitor.yaml --safe-mode
```

`--render-once` validates and paints without activating providers, so live data
surfaces are intentionally empty in that mode. Run interactively to see the
feeds populate independently. The examples target a Linux/POSIX development
environment and assume their named commands are installed (`ps`, `df`, `du`,
`findmnt`, `git`, `env`, `locale`, `uname`, `getent`, `who`, and `python3`).
`git_activity.yaml` also expects the current directory to be a Git repository.
Press `Ctrl-X` to quit any interactive example.

## Python library examples

![The Kanban deck moves between example states](../docs/assets/animation/kanban_deck.gif)

| File | Public API demonstrated |
|---|---|
| [`python/headless_backend.py`](python/headless_backend.py) | Transactional headless rendering and frame inspection |
| [`python/provider_fanout.py`](python/provider_fanout.py) | Providers, subscriptions, application queue, and virtual time |
| [`python/provider_table_app.py`](python/provider_table_app.py) | High-level Application/DOM construction, concise async CallableProvider, native binding, inferred Table columns, and headless lifecycle |
| [`python/scoped_blocking_work.py`](python/scoped_blocking_work.py) | Public scoped `app.workers.run_blocking`, bounded worker/queue configuration, off-loop file I/O, mounted-state update, and worker diagnostics |
| [`python/scoped_cpu_work.py`](python/scoped_cpu_work.py) | Public scoped `app.workers.run_cpu`, bounded process concurrency/queueing, importable safe-value worker calls, concurrent isolated summaries, and process diagnostics |
| [`python/foreign_thread_updates.py`](python/foreign_thread_updates.py) | Public `post_to_ui`/`call_in_loop` adapters, weak widget targets, bounded queue admission, and UI-writer result delivery from a simulated native callback thread |
| [`python/runtime_event_channels.py`](python/runtime_event_channels.py) | Lifecycle-scoped channels consuming declarative runtime events through the public `ChannelHub` |
| [`python/system_dashboard.py`](python/system_dashboard.py) | Five native system providers composed through Dock, Split, Stack, Frame, ProgressBar, ListView, Label, StatusBar, layout, and transactional headless rendering |
| [`python/showcase.py`](python/showcase.py) | Deterministic catalog tour: keyed TableModel table, dependency-ordered AgentGraph, AgentDiffView over a real unified diff, gauges, StatusBar — one composed frame, identical on every host |
| [`python/observability_console.py`](python/observability_console.py) | Tag telemetry engine, the inspector telemetry-lane projection, doctor's telemetry check, and the shipped JSONL audit exporter attached through the unified registry seam |
| [`python/command_registry.py`](python/command_registry.py) | Typed semantic commands, handlers, invocation, and correlation |
| [`python/tag_queries.py`](python/tag_queries.py) | Live widget index, query planning, compiled selectors, and dependency-driven read-only derived tags |
| [`python/agent_diff_review.py`](python/agent_diff_review.py) | Bounded unified-diff model, inline/side projections, changed spans, and inspection |
| [`python/agent_task_graph.py`](python/agent_task_graph.py) | Headless graph/detail rendering, task dependencies and states, semantic navigation, frozen tag selection, capability-checked batch retry, and inspection |
| [`python/operations_palette.py`](python/operations_palette.py) | One live shared-query catalog over commands, aliases, providers, and widgets; disabled reasons, typed argument entry, sensitive-input redaction, headless painting, invocation, and recent actions |
| [`python/view_lifecycle.py`](python/view_lifecycle.py) | Full six-state View lifecycle, atomic switching, guarded WIP timeout, worker-death projection, retained focus/scroll/selection/filter state, event history, and inspection |
| [`python/widget_worker_dashboard.py`](python/widget_worker_dashboard.py) | Qualified-name custom-widget work, exact bounded JSON, concurrent off-writer summaries, lane-2 delivery, counters, and headless dashboard rendering |
| [`python/loading_compositions.py`](python/loading_compositions.py) | Busy-display compositions from registered surfaces: single-field StatusBar loading state, container `loading` overlay, and indeterminate ProgressBar |
| [`python/theme_parade.py`](python/theme_parade.py) | One scene under all ten builtin themes: `StyleEngine.apply_theme_change` re-skins a live tree, `parse_markup` spans re-resolve against each theme's token table, instance-styled labels, gauges, keyed table, StatusBar — byte-identical with the C++ twin against the golden fixture |
| [`python/color_roundtrip.py`](python/color_roundtrip.py) | ANSI/VT backend over an in-memory transport; SGR color ramps (truecolor/named/indexed), OSC 8 hyperlinks, cursor-visibility probes, markup spans — the VT-bytes-to-cells roundtrip proved against checked-in fixtures |
| [`python/boot_cinematic.py`](python/boot_cinematic.py) | Scheduler-driven boot screen on one `VirtualClock`: `call_every`/`call_at` animate a ten-entry spinner-catalog grid, three ProgressBar gauges 0→100, a tail-following TextView typewriter log, and an animated loading StatusBar; closes with a reduced-motion freeze frame — byte-identical with the C++ twin against the golden fixture |
| [`python/focus_timer.py`](python/focus_timer.py) | Deterministic pomodoro: scheduler-driven countdown (ProgressBar + mm:ss label), keyed session table, completion Dialog with DialogAction buttons, stacked NotificationCenter cards, ViewRegistry switch to a stats view — byte-identical with the C++ twin against the golden fixture |
| [`python/kanban_deck.py`](python/kanban_deck.py) | Three-lane kanban board of markup-tagged cards: `CommandRegistry` registration and invocation drive two cross-lane card moves, lane footers and StatusBar totals update per move, TextView markup tag decorations — byte-identical with the C++ twin against the golden fixture |
| [`python/million_rows.py`](python/million_rows.py) | One-million-row virtualized grid: custom `Widget.on_paint` over `compute_visible_range`/`visible_rows`/`KeyedScrollAnchor`, index-derived lazy model with per-frame materialization accounting, scripted crawl/jump/settle scroll on the virtual-clock scheduler — byte-identical with the C++ twin against the golden fixture |
| [`python/worker_forge.py`](python/worker_forge.py) | Six scoped CPU jobs on one virtual clock: progress lanes, keyed job table, one cancelled job, one 50 ms deadline miss, animated StatusBar — spawn-isolated workers fan in deterministic summaries — byte-identical with the C++ twin against the golden fixture |
| [`python/harness_theater.py`](python/harness_theater.py) | The first example on the testing harness itself: `HeadlessHarness` mounts the stage, `inject_key`/`inject_text` ride the backend event path into the auto-focused echo input, a capture-phase router handler counts key presses, `settle` drains to quiet, the scoped event tap observes every injection — byte-identical with the C++ twin against the golden fixture |
| [`python/terminal_probe.py`](python/terminal_probe.py) | Backend capability negotiation report: `backend.capabilities` (`avui.caps/v1`) projected onto a `Tabs` stack of two-column capability → value tables (input/output/color/text/geometry pages walked via `set_active_index`), per-page StatusBar field, machine-readable `key=value` summary with derived `truecolor`/`osc52`/`pixel_mouse`/`kitty_keyboard` flags — byte-identical with the C++ twin; `--live` probes the real terminal |
| [`python/i18n_hello.py`](python/i18n_hello.py) | Localization greeting wall: shipped builtin English catalog through the messages seam plus in-memory pt-BR/ja demo catalogs via the public catalog constructor, `CatalogChain` fallback, plural families (including the other-only ja family), duration decomposition, a raw-UTF-8 ascii-fallback row with the no-fold gap noted in-frame — byte-identical with the C++ twin against the golden fixture |

Run any script against the source checkout:

```sh
PYTHONPATH=python python examples/python/headless_backend.py
PYTHONPATH=python python examples/python/provider_fanout.py
PYTHONPATH=python python examples/python/provider_table_app.py
PYTHONPATH=python python examples/python/scoped_blocking_work.py
PYTHONPATH=python python examples/python/scoped_cpu_work.py
PYTHONPATH=python python examples/python/foreign_thread_updates.py
PYTHONPATH=python python examples/python/runtime_event_channels.py
PYTHONPATH=python python examples/python/showcase.py
PYTHONPATH=python python examples/python/observability_console.py
PYTHONPATH=python python examples/python/system_dashboard.py
PYTHONPATH=python python examples/python/command_registry.py
PYTHONPATH=python python examples/python/tag_queries.py
PYTHONPATH=python python examples/python/agent_diff_review.py
PYTHONPATH=python python examples/python/agent_task_graph.py
PYTHONPATH=python python examples/python/operations_palette.py
PYTHONPATH=python python examples/python/view_lifecycle.py
PYTHONPATH=python python examples/python/widget_worker_dashboard.py
PYTHONPATH=python python examples/python/loading_compositions.py
PYTHONPATH=python python examples/python/theme_parade.py
PYTHONPATH=python python examples/python/color_roundtrip.py
PYTHONPATH=python python examples/python/boot_cinematic.py
PYTHONPATH=python python examples/python/focus_timer.py
PYTHONPATH=python python examples/python/kanban_deck.py
PYTHONPATH=python python examples/python/million_rows.py
PYTHONPATH=python python examples/python/worker_forge.py
PYTHONPATH=python python examples/python/harness_theater.py
PYTHONPATH=python python examples/python/terminal_probe.py
PYTHONPATH=python python examples/python/i18n_hello.py
```

## C++ library examples

[![Embedding a native host](../docs/assets/diagrams/cpp.svg)](../docs/assets/diagrams/cpp.png)

| File | Public API demonstrated |
|---|---|
| [`cpp/headless_backend.cpp`](cpp/headless_backend.cpp) | Linking `avui_core`, transactional headless output, and inspection |
| [`cpp/declarative_host.cpp`](cpp/declarative_host.cpp) | Parsing an in-memory application and driving the embedded declarative runtime host |
| [`cpp/theme_parade.cpp`](cpp/theme_parade.cpp) | The Python `theme_parade` scene in C++: builtin theme catalog, `StyleEngine` theme swap, markup spans, and byte-identical parade output verified against the golden fixture at startup |
| [`cpp/color_roundtrip.cpp`](cpp/color_roundtrip.cpp) | Loading the raw VT fixture, projecting it through `avui::testing::VtScreen`, and proving byte-identical visible cells against the Python twin |
| [`cpp/boot_cinematic.cpp`](cpp/boot_cinematic.cpp) | The Python `boot_cinematic` sequence in C++: scheduler `call_every`/`call_at` over the virtual clock, spinner-catalog grid, ProgressBar gauges, typewriter log, animated StatusBar, reduced-motion freeze — byte-identical output verified against the golden fixture at startup |
| [`cpp/focus_timer.cpp`](cpp/focus_timer.cpp) | The Python `focus_timer` pomodoro scene in C++: virtual-clock scheduler ticks, keyed table merges, modal Dialog + notification overlays, atomic view switching — output byte-verified against the golden fixture at startup |
| [`cpp/kanban_deck.cpp`](cpp/kanban_deck.cpp) | The Python `kanban_deck` board in C++: command-driven card moves through `avui::commands::CommandRegistry`, markup tag spans, and byte-identical board frames verified against the golden fixture at startup |
| [`cpp/million_rows.cpp`](cpp/million_rows.cpp) | The Python `million_rows` scene in C++: a custom `Widget` over the virtualization primitives (`compute_visible_range`, `for_each_visible_row`, `KeyedScrollAnchor`), scripted scroll on the virtual-clock scheduler, and byte-identical output verified against the golden fixture at startup |
| [`cpp/worker_forge.cpp`](cpp/worker_forge.cpp) | The Python `worker_forge` scene in C++: the same six-job fan-out on the widget worker facility (progress lanes, keyed table, cancellation, deadline miss) — output byte-verified against the golden fixture at startup |
| [`cpp/harness_theater.cpp`](cpp/harness_theater.cpp) | The Python `harness_theater` scenario in C++: the same harness-driven stage (mount, inject, settle, observe; tap verdicts via the harness journal) — output byte-verified against the golden fixture at startup |
| [`cpp/terminal_probe.cpp`](cpp/terminal_probe.cpp) | The Python `terminal_probe` report in C++: the same capability walk over `avui::backend` capabilities rendered page by page — output byte-verified against the golden fixture at startup |
| [`cpp/i18n_hello.cpp`](cpp/i18n_hello.cpp) | The Python `i18n_hello` wall in C++: the same builtin catalog, demo catalogs, plural families and duration formats through `avui::i18n` — output byte-verified against the golden fixture at startup |

**Reading the Worker Forge frames.** In the first frame all six jobs
report progress. In the second, four succeed, Delta is cancelled and
Echo misses its 50 ms deadline. The two headless programs control when
work can finish. C++ holds the executor until the writer delivers the
cancellation and advances virtual time. Python lets four spawned jobs
finish while the two supervised children wait for the parent to stop
them. This keeps the result independent of CPU speed. Compare either
program's output with [the shared frame](fixtures/worker-forge-frame.txt).
Use `python examples/python/worker_forge.py --live` from the repository
root with AVUI installed to run the payloads on the wall clock.

Examples build by default through `AVUI_BUILD_EXAMPLES`:

```sh
scripts/configure.sh
cmake --build build --target \
  avui-example-headless avui-example-declarative-host \
  avui-example-theme-parade avui-example-color-roundtrip \
  avui-example-boot-cinematic avui-example-focus-timer \
  avui-example-kanban-deck avui-example-million-rows \
  avui-example-worker-forge avui-example-harness-theater \
  avui-example-terminal-probe avui-example-i18n-hello
build/cpp/avui-example-headless
build/cpp/avui-example-declarative-host
build/cpp/avui-example-theme-parade
build/cpp/avui-example-color-roundtrip
build/cpp/avui-example-boot-cinematic
build/cpp/avui-example-focus-timer
build/cpp/avui-example-kanban-deck
build/cpp/avui-example-million-rows
build/cpp/avui-example-worker-forge
build/cpp/avui-example-harness-theater
build/cpp/avui-example-terminal-probe
build/cpp/avui-example-i18n-hello
```

The C++ binaries and native validation/layout construction of every declarative
dashboard are registered with CTest. The Python suite also runs every Python
example in a clean subprocess, validates the complete declarative gallery
against the generated application schema, and enforces the gallery's minimum
provider, binding, widget-diversity, and layout-composition guarantees.

## Polyglot C-ABI embedding examples

The same five embedding examples exist in six host languages, all consuming the
pure C ABI (`libavui_c.so`, 22 manifest functions, headers under
[`cpp/include/avui/c/`](../cpp/include/avui/c)) with no C++ knowledge
required. Every implementation's stdout is byte-identical to the frozen
fixtures in [`bindings/examples-expected/`](../bindings/examples-expected/),
checked by [`python/tests/test_polyglot_examples.py`](../python/tests/test_polyglot_examples.py)
(30 cases: 6 languages × 5 examples; skips cleanly where a toolchain is
absent).

| Example | Contract demonstrated |
|---|---|
| `01_boot_probe` | ABI version contract (packed 65536 → 1.0), runtime create/destroy, app-id copy roundtrip (embedded NULs preserved, trailing NUL uncounted), fresh runtime drains zero messages |
| `02_event_bus` | Exact/prefix/wildcard subscriptions; calling-thread callbacks fire synchronously at emit while UI callbacks fire at drain; unsubscribe accounting |
| `03_headless_terminal` | Headless session acquire at 120x30, input-mode flag bits, double-acquire → `terminal.already_acquired`, idempotent release |
| `04_contracts` | Allocator pairing, embedded-NUL app-id roundtrip, invalid-UTF-8 rejection → `abi.invalid_utf8`, error copy/clear lifecycle |
| `05_diagnostics` | Log-sink attachment, shutdown reason, parent-first destroy, app handle after destroy → `abi.handle_detached` |

| Language | Binding | FFI mechanism | Runner |
|---|---|---|---|
| C | [`bindings/c/`](../bindings/c) | direct calls against the published headers | `bindings/c/run_one.sh` |
| Rust | [`bindings/rust/`](../bindings/rust) | `avui-sys` crate over the same headers | `bindings/rust/run_one.sh` |
| Go | [`bindings/go-cgo/`](../bindings/go-cgo) | cgo wrappers (runtime, app, session, callback trampolines) | `bindings/go-cgo/run_one.sh` |
| Java | [`bindings/java/`](../bindings/java) | `java.lang.foreign` (Panama): downcalls + upcall stubs | `bindings/java/run_one.sh` |
| Node/TypeScript | [`bindings/node/`](../bindings/node) | built-in `node:ffi`; TypeScript runs natively via type stripping, zero npm dependencies | `bindings/node/run_one.sh` |
| Free Pascal | [`bindings/pascal/`](../bindings/pascal) | external-decl unit, packed records, cdecl callbacks | `bindings/pascal/run_one.sh` |

Every binding directory follows one runner contract: `run_one.sh <example-name>`
runs exactly that example, streams its stdout, and exits 0 when all of its
assertions hold. Run any of them (after staging the shared libraries once):

```sh
bash bindings/scripts/stage-native.sh
bash bindings/c/run_one.sh 01_boot_probe
bash bindings/rust/run_one.sh 02_event_bus
bash bindings/go-cgo/run_one.sh 03_headless_terminal
bash bindings/java/run_one.sh 04_contracts
bash bindings/node/run_one.sh 05_diagnostics
bash bindings/pascal/run_one.sh 01_boot_probe
```

Run the whole cross-language parity battery:

```sh
cd python && .venv/bin/python -m pytest tests/test_polyglot_examples.py -q
```


## Reference applications

Each directory has its own scenario and entry points. Study the smallest
application that crosses the boundary you need. These larger consumers use
the same runtime as the isolated controls above.

| Start with | Then compare |
|---|---|
| [Declarative dashboard](reference/declarative_dashboard/) | [Hybrid application](reference/hybrid_application/) for host-provided behavior |
| [System dashboard](reference/system_dashboard/) | [Process viewer](reference/process_viewer/) for keyed rows, [log viewer](reference/log_viewer/) for streams |
| [Admin console](reference/admin_console/) | [Approval flow](reference/approval_flow/) for decisions and expiry |
| [Agent chat](reference/agent_chat_harness/) | [Interactive REPL](reference/interactive_repl/) for command discovery |
| [Tool inspector](reference/tool_inspector/) | [Diff review](reference/diff_review/) for proposed changes |
| [Custom widget plugin](reference/custom_widget_plugin/) | [Headless test suite](reference/headless_test_suite/) for repeatable assertions |
