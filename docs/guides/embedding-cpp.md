# Embed AVUI in a C++17 host

[![Configure a consumer, acquire one session, drive the writer and release](../assets/diagrams/cpp.svg)](../assets/diagrams/cpp.png)

Start with the part of the host that already owns the clock and the event loop.
There are three useful entry points, each with a different owner.

| The host has… | Open this working program | What AVUI does |
|---|---|---|
| A buffer of cells ready to draw | [One transaction](../../examples/cpp/headless_backend.cpp) | Commit styled runs to an in-memory terminal |
| A validated document and a backend | [Declarative host](../../examples/cpp/declarative_host.cpp) | Construct the widget tree, activate services and drive a cycle |
| A scheduler and threads that produce updates | [Writer handoff](../demos/native/main.cpp) | Bind a writer, admit cross-thread work and retire a session |

## Build and verify the installation boundary

From the checkout, build the examples and install an isolated prefix.
These commands assume a single-configuration generator and the dependencies
listed in [Getting started](getting-started.md). Use a fresh build directory
when switching from static to shared libraries.

```sh
cmake -S . -B build -DAVUI_BUILD_EXAMPLES=ON
cmake --build build --parallel 2
build/cpp/avui-example-headless
build/cpp/avui-example-declarative-host
cmake --install build --prefix "$PWD/build/prefix"
cmake -S docs/demos/native -B build/writer -DCMAKE_PREFIX_PATH="$PWD/build/prefix"
cmake --build build/writer
build/writer/writer
```

The last command prints `Delivered on the UI writer`. This consumer uses
[find_package and a single imported target](../demos/native/CMakeLists.txt).
Compiling it separately catches a missing installed header or transitive
dependency that an in-tree include path could conceal. To diagnose a wrong
installation, check `AVUI_DIR` in the consumer's CMake cache before adding
include paths manually.

## Choose your libraries

Read the [target definitions](../../cpp/CMakeLists.txt) alongside this table.
Targets in an installed prefix depend on which components were built.

| Target | Responsibility | Switch |
|---|---|---|
| `AVUI::core` | Runtime, rendering, headless backend, widgets and data | Base library |
| `AVUI::render` | Rendering interface linked to core | Base build |
| `AVUI::config` | Parsing, validation and declarative hosting | `AVUI_BUILD_CONFIG` |
| `AVUI::terminal` | Direct ANSI/VT terminal backend | `AVUI_BUILD_ANSI_VT` |
| `AVUI::backend_ncurses` | Independent ncurses implementation | `AVUI_BACKEND_NCURSES`, off by default |
| `AVUI::adapters` | MCP and AHP adapters | `AVUI_BUILD_ADAPTERS`, off by default |
| `AVUI::c` | C facade for foreign callers | [ABI manual](abi-bindings.md) |

The CLI build target is `avui_cli`. Its output is `avui-run`. Keep the
package version, generated headers and compiled libraries together when
moving an installation. Check the [C++ index](../reference/api-cpp.md) for
the defining header and stability of a name.

## Follow one post across a thread boundary

The [complete consumer](../demos/native/main.cpp) constructs an
[avui::Runtime](../../cpp/include/avui/runtime/embedding.hpp), an in-memory
screen and finally a [TerminalSession](../../cpp/include/avui/runtime/terminal_session.hpp).
Destruction happens in reverse order. `external_backend` borrows the screen,
so that order keeps it alive through the last release.

```cpp
auto result = avui::PostResult::Rejected;
std::thread producer([&] {
    result = runtime.post_to_ui([&] { received = runtime.is_writer_thread(); });
});
producer.join();
```

The join makes reading `result` safe. It says nothing about `received`.
The queue can accept the function while the writer is still blocked in
`join()`. The next `run_loop_once()` drains work on the acquiring thread.
Only then does the example inspect `received`. The captured variables stay
alive until the session closes. For a long-lived producer, carry owned data
and a destination identity that can be checked again at delivery.

- Use `run_loop()` when AVUI can own the calling thread until shutdown.
  Calling it again from an event handler is a nested-loop error.
- Use `run_loop_once()` when the host schedules turns. Bound the idle wait
  through the session configuration and give both systems time to progress.
- `post_to_ui` returns a `PostResult`. Count rejections and decide whether
  newer state supersedes older work before supplying a coalescing key.
- `spawn_worker` runs blocking work on a bounded executor. A supplied executor
  stays host-owned. Cancellation suppresses completion delivery and cannot
  interrupt arbitrary code already running. Keep finite timeouts in the work.
- Call `request_shutdown`, allow the loop to process the request, then release.
  The session destructor is the last line of defense if a call throws.

[![How cancellation and release lead to terminal restoration](../assets/diagrams/session.svg)](../assets/diagrams/session.png)

Reacquiring after termination can replace the application inside the same
runtime. Its ID and injected clock survive. A reference from `application()`
belongs to the writer and the current lifetime. During replacement, foreign
calls can see `runtime.rebirth_in_progress`. Re-resolve the intended target
after acquisition and retry only work that is still appropriate. The
[implementation](../../cpp/src/runtime/embedding.cpp) also accounts for worker
results dropped during this interval.

## Inspect the pixels separately from the loop

The headless example initializes the backend, begins a transaction, writes
three runs using absolute coordinates, sets a title and checks `commit()`.
Look at `plain_text()` for the words and at `styled_runs()` for attributes.
A failed commit means a frame needs repair. Advancing a playback cursor on
that path would skip content. The example splits ASCII by byte. For Unicode
input use the [grapheme](../../cpp/include/avui/text/grapheme.hpp) and
[width](../../cpp/include/avui/text/width.hpp) APIs before constructing cells.

The declarative example goes one level higher. It checks the plan, moves it
into `DeclarativeRuntimeHost`, borrows the backend and virtual clock, calls
`start()` and `run_cycle()`, requests shutdown, and runs another cycle.
A single turn is sufficient for this particular static fixture. For a live
provider, advance until the intended data predicate holds or a deadline
expires. See the [native runtime tests](../../cpp/tests/config/test_config_runtime_host.cpp)
for examples of completion, restore and timeout boundaries.
