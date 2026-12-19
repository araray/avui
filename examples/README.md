# Examples

The gallery has two parts:

- declarative applications, which exercise the standalone runner and execute
  real commands;
- small C++ and Python programs, which consume AVUI as an embedded library.

All commands below are run from the repository root.

## Showcase frame

The deterministic tour of the catalog —
[`python/showcase.py`](python/showcase.py) renders this byte-identically
on every host and runtime (synthetic data, no live providers):

```
                               AVUI showcase — one document model, every surface composed
+ Fleet — keyed table model ------------------------------------------+|+ Rollout — dependency-ordered task graph -----+
|                                                                     |||                                              |
| shard   cpu    resident   state                                     |||   [+] succeeded · probe fleet health         |
| shard-1 34.2   12582912   ready                                     |||   [+] succeeded · draft rollout plan  ← pro… |
| shard-2 81.7   40263193   ready                                     |||   [?] waiting-approval · plan review  ← plan |
| shard-3 12.1   9327104    ready                                     |||   [>] running · migrate shard 7  ← review    |
| shard-4 0.4    7340032    draining                                  |||   [ ] pending · verify dashboards  ← migrate |
| shard-5 55.5   21233664   ready                                     |||   [ ] pending · rollback window  ← migrate   |
| shard-6 97.9   44040192   degraded                                  |||                                              |
| shard-7 62.3   28311552   migrating                                 ||| probe fleet health                           |
|                                                                     ||| State: [+] succeeded                         |
|                                                                     ||| Kind: task                                   |
|                                                                     |||                                              |
|                                                                     ||+ waiting-approval highlighted · Ctrl-N next … +
|                                                                     ||------------------------------------------------
+ 7 shards · identity stable across appends --------------------------+|+ Plan change — unified diff review -----------+
-----------------------------------------------------------------------||                                              |
```

(The full frame adds the plan-diff review panel below the task graph; run
it to see all four surfaces.)

## Declarative gallery

| File | Live command sources | Composition demonstrated |
|---|---|---|
| [`hello.yaml`](hello.yaml) | static provider | Frame + Label + Button |
| [`declarative/process_monitor.yaml`](declarative/process_monitor.yaml) | `ps`, `/proc/meminfo` reader, `who` | Dock + Split + Stack; process Table, memory ProgressBar, session ListView |
| [`declarative/disk_usage.yaml`](declarative/disk_usage.yaml) | `df`, `du`, `findmnt`, `statvfs` reader | Nested splits; two Tables, mount ListView, filesystem ProgressBar |
| [`declarative/git_activity.yaml`](declarative/git_activity.yaml) | `git log`, `git status`, `git branch` | Dock + Grid + Stack; two Tables, branch ListView, repository TreeView |
| [`declarative/environment_browser.yaml`](declarative/environment_browser.yaml) | `env`, `locale`, `uname`, PATH reader | Flex + Grid + Split; three Tables and ordered PATH ListView |
| [`declarative/user_accounts.yaml`](declarative/user_accounts.yaml) | `getent passwd`, `getent group`, `who` | Dock + Grid + Split; account/group Tables and session ListView |
| [`declarative/live_stream.yaml`](declarative/live_stream.yaml) | three concurrent finite Python JSONL streams | Nested splits; append/upsert Tables, stream TextView, ProgressBar, provider fan-out |

These are deliberately composed dashboards rather than one-provider widget
samples. Every declarative gallery application has at least three independent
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
need an explicit trusted grant. Each example uses an argv array rather than a
shell command and keeps output/queues bounded:

```sh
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
```

## C++ library examples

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

Examples build by default through `AVUI_BUILD_EXAMPLES`:

```sh
scripts/configure.sh
cmake --build build --target \
  avui-example-headless avui-example-declarative-host \
  avui-example-theme-parade avui-example-color-roundtrip \
  avui-example-boot-cinematic avui-example-focus-timer \
  avui-example-kanban-deck avui-example-million-rows
build/cpp/avui-example-headless
build/cpp/avui-example-declarative-host
build/cpp/avui-example-theme-parade
build/cpp/avui-example-color-roundtrip
build/cpp/avui-example-boot-cinematic
build/cpp/avui-example-focus-timer
build/cpp/avui-example-kanban-deck
build/cpp/avui-example-million-rows
```

The C++ binaries and native validation/layout construction of every declarative
dashboard are registered with CTest. The Python suite also runs every Python
example in a clean subprocess, validates the complete declarative gallery
against the generated application schema, and enforces the gallery's minimum
provider, binding, widget-diversity, and layout-composition guarantees.
