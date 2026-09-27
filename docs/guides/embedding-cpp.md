# Embedding AVUI/C++

How to embed the AVUI/C++ runtime in a host application: construct the
application, own a backend, drive frames, and restore the terminal. Every
symbol below is in the checked API reference (`docs/reference/api-cpp.md`)
and the examples under `examples/` run against this exact surface.

## Linking

```sh
cmake -S . -B build && cmake --build build -j4
```

The default build produces `avui_core`, `avui_config`, `avui_terminal`
static archives plus the `avui-run` CLI. Link `AVUI::core` (CMake export
namespace; see ADR-0005 for the frozen names) and set
`AVUI_BUILD_ADAPTERS=ON` when you need the MCP/AHP adapter library —
minimal builds contain no adapter code and their capability profiles say
so truthfully.

## The application object

`avui::Application` (or the facade in `avui/app.hpp` for the Python-parity
embedding surface) owns the single writer rule: all live UI mutation
happens on the application writer thread; off-thread work returns through
the bounded application queue.

```cpp
#include <avui/app.hpp>

avui::Application app{"my-host", /*clock=*/nullptr};
app.set_root(std::make_shared<MyRoot>());
app.stop(0, "done");
return app.run();
```

- Construction is inert: no terminal is acquired, no threads start.
- `stop(exit_code, reason)` requests shutdown from any thread; `run()`
  drives the loop on the calling thread and returns the exit code.
- `run_until_stopped()` is the awaitable form for hosts that already own
  an event loop.

## Backends and TerminalSession

- `HeadlessBackend` renders frames in memory for tests and CI: begin a
  transaction, write runs, commit, read `plain_text()` — exactly the
  pattern in `examples/cpp/headless_backend.cpp`.
- The interactive terminal backends (POSIX/ANSI-VT, Windows VT, legacy
  console, ConPTY) are acquired through the terminal session objects in
  `avui/backend/`; `RuntimeSession` owns mode changes and restores the
  original streams even when startup fails partway.
- Degraded environments degrade along the fixed ladder
  (truecolor → 256 → 16 → 8 → mono); `TERM=dumb` refuses interactive
  mode with a typed error and render-once still works.

## Options and targets

CMake options: `AVUI_BUILD_TESTS`, `AVUI_BUILD_EXAMPLES`,
`AVUI_BUILD_ANSI_VT` (disabling removes only interactive terminal
acquisition), `AVUI_BUILD_ADAPTERS`. The C ABI target `avui_c` builds the
stable facade for FFI consumers; see the ABI guide for ownership rules.

## What to read next

- `docs/reference/api-cpp.md` — the generated, drift-checked reference
- `examples/reference/*/cpp/` — complete embedding consumers
- `docs/guides/portability.md` — the degradation matrix
