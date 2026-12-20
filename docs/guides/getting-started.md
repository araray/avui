# Getting started

[![From document to first frame](../assets/diagrams/document.svg)](../assets/diagrams/document.png)

Choose a runner, build it and inspect a committed frame. The
[component manual](../reference/components.md) provides shorter examples
for each control. For the reasoning behind the examples, follow the
[architecture map](architecture.md) and the [CLI manual](cli.md).

## What AVUI is

AVUI is a general-purpose terminal UI framework for rich, responsive,
data-driven text applications, specified once
([`docs/specs/`](../specs/)) and realized twice:

- **AVUI/C++** — an embeddable C++17 library plus a native declarative
  runner executable, `avui-run`.
- **AVUI/Python** — a Python package (import name `avui`) that is both an
  embeddable library and a complete declarative CLI/runtime exposed as the
  `avui` console script. It is a native implementation, not a wrapper around
  the C++ runner.

The two realizations are kept at parity wherever the specification requires
it. Public and release names are frozen by
[`docs/decisions/ADR-0005-od01-package-release-naming.md`](../decisions/ADR-0005-od01-package-release-naming.md):
project name **AVUI**, Python distribution/import/console script `avui`,
C++ source package `avui-cpp`, CMake package `AVUI` (`find_package(AVUI
CONFIG)`, exported namespace `AVUI::`), executables `avui-run` (runner) and
the reserved `avui-reset`. Artifact versions remain literal `0.0.0` until
release qualification; `avui version` / `avui-run version` report the
version, the application-schema identifier (`avui.app/v1`), the profile
matrix (`avui.profiles/v1`), the lint catalog (`avui.lints/v1`), and the ABI
status (`not-published`).

## Choosing how to use AVUI

| You want… | Use | Start with |
|---|---|---|
| A dashboard or console with no application code — data sources, layout, and keybindings declared in one versioned YAML file | The declarative runner (`avui run`, `avui-run run`) | `examples/hello.yaml`, the gallery in [`examples/README.md`](../../examples/README.md) |
| To embed a terminal UI inside a larger Python program, with asyncio and typed APIs | The `avui` Python package as a library | `examples/python/provider_table_app.py` |
| To embed a terminal UI in a C++ application or tool, with no Python dependency | The `avui_core` / `avui_config` C++ libraries | `examples/cpp/headless_backend.cpp`, `examples/cpp/declarative_host.cpp` |
| A declared layout with code-registered behaviors mixed in | Hybrid mode (declarative shell + code) | The Python `agent-repl` surfaces and the declarative host example |

Practical rules of thumb:

- Declarative documents can only *reference registered names* — widgets,
  providers, commands, transforms — never embed arbitrary code. If your
  application needs logic that is not expressible through providers,
  models, bindings, and commands, write it against the library API (either
  language) or extend the registry.
- Both runtimes execute the same `avui.app/v1` documents, apply the same
  ten-stage validation pipeline, and honor the same trust/profile/capability
  rules, so a validated document runs under either runner.
- Everything the runners do off-terminal (`validate`, `inspect`,
  `explain-layout`, `doctor`, `config normalize`, `config migrate`) is
  inert: it never starts providers, imports plugins, or acquires a
  terminal.

## Installing AVUI/Python

The package metadata declares Python 3.11+ (PEP 621, `requires-python
>=3.11`) with runtime dependencies `jsonschema`, `PyYAML`, and
`unicodedataplus` (the exact Unicode 15.1 data shared with the C++
generated tables).

The PyPI distribution name is `avui` (ADR-0005). Until the first qualified
release, install from a source checkout:

```sh
pip install ./python            # runtime install: library + `avui` CLI
pip install -e "./python[dev]"  # development install: pytest, ruff, mypy
```

Optional feature extras exist per the packaging matrix
(`pip install "./python[mcp]"`, `./python[ahp]`, `./python[http]`,
`./python[devtools]`, `./python[compat]`). Each extra is the install-time
gate for one optional
surface; installing it never enables the feature at runtime by itself —
declaration and consent gates still apply — and today the extras carry no
additional third-party requirements because the gated surfaces are
implemented on the standard library.

Verify the install:

```sh
avui version
avui doctor
```

`doctor` is read-only: it reports the terminal capability profile, backend
availability, state/config path health, plugin-path hygiene, and
secret-provider reachability, with remediation lines for anything degraded.

## Building AVUI/C++

Prerequisites: a C++17 compiler, CMake ≥ 3.20, `nlohmann_json` ≥ 3.11, and
`yaml-cpp` ≥ 0.7 (required by the declarative configuration component,
built by default). Unicode data is bundled by default; no ICU runtime is
needed (set `-DAVUI_UNICODE=icu` only if you specifically want the ICU
build, which requests ICU ≥ 63 with the uc component). CMake also uses a
Python 3 interpreter for generated artifacts. With tests enabled it looks
for GoogleTest 1.14 and can fetch the pinned source if it is missing.
See the [build definitions](../../cpp/CMakeLists.txt).

Build everything (library, tests, examples, runner):

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug
cmake --build build --parallel 2
build/cpp/avui-run version
```

Or use the checked-in helpers, which do the same thing:

```sh
scripts/configure.sh
scripts/build.sh
scripts/test.sh        # ctest + pytest
```

Build options (`cmake -DL<OPTION>=<VALUE>`):

| Option | Default | Meaning |
|---|---|---|
| `AVUI_BUILD_TESTS` | `ON` | Build the native test suite |
| `AVUI_BUILD_EXAMPLES` | `ON` | Build the C++ library examples |
| `AVUI_BUILD_CONFIG` | `ON` | Build the declarative configuration component (needs yaml-cpp) |
| `AVUI_BUILD_CLI` | `ON` | Build the `avui-run` runner (`AVUI_BUILD_CLI` requires `AVUI_BUILD_CONFIG`) |
| `AVUI_BUILD_ANSI_VT` | `ON` | Build the direct native ANSI/VT backend |
| `AVUI_BUILD_SHARED` / `AVUI_BUILD_STATIC` | `OFF` / `ON` | Library flavors |
| `AVUI_INSTALL` | `ON` | Generate install/package metadata (`AVUIConfig.cmake`, pkg-config files) |
| `AVUI_BUILD_ADAPTERS` | `OFF` | Build the optional MCP/AHP control adapters |
| `AVUI_BACKEND_NCURSES` | `OFF` | Build the independent ncurses/terminfo backend |

A minimal/core-only build keeps validation, safe mode, render-once, layout
explanation, and doctor support, and drops only interactive terminal
acquisition:

```sh
cmake -S . -B build-core -DCMAKE_BUILD_TYPE=Debug \
  -DAVUI_BUILD_TESTS=OFF -DAVUI_BUILD_EXAMPLES=OFF -DAVUI_BUILD_ANSI_VT=OFF
cmake --build build-core -j
```

With the ANSI/VT backend compiled out, `avui-run run` rejects an
interactive launch with a typed environment error instead of starting
half-configured. The retired `AVUI_ENABLE_CONFY` option is rejected
explicitly (configure fails: AVUI's configuration pipeline is its own).
The optional MCP/AHP control adapters are gated by `AVUI_BUILD_ADAPTERS`
(OFF by default) — there is no `AVUI_ENABLE_MCP` option, and the
protocol-neutral control contract does not advertise an unimplemented MCP
link target.

## First substantial application

Run the following examples from the repository root. The filesystem
dashboard needs the POSIX utilities in its provider definitions.

### 1. Declarative — a live filesystem dashboard

Save this as `fs_snapshot.yaml`:

```yaml
schema: avui.app/v1
application:
  name: Filesystem Snapshot
  id: com.example.fs-snapshot
  profile: dashboard

providers:
  filesystems:
    type: command
    argv: [df, -h]
    parser:
      kind: columns
      names: [source, size, used, available, percent, target]
      skip_rows: 1
    interval: 5
    jitter: 0
    timeout: 3
    stale_after: 15
    max_output: 262144
  headline:
    type: static
    value: "Filesystem snapshot - df refreshes every 5 seconds"
    stale_after: 3600

models:
  fs-rows:
    type: table
    key: target
    columns:
      - {key: target, name: Mounted, type: string, width: "fr(2)"}
      - {key: source, name: Device, type: string, width: "fr(2)"}
      - {key: size, name: Size, type: string, width: "cells(6)"}
      - {key: percent, name: Used, type: string, width: "cells(6)"}
    buffer: {capacity: 256, eviction: drop-oldest}

bindings:
  - id: fs-feed
    source: provider:filesystems
    target: model:fs-rows
    merge: replace
  - id: headline-feed
    source: provider:headline
    target: widget:headline.text

commands:
  quit: {command: command:app.quit}

keymaps:
  - {key: Ctrl+X, command: command:quit}

views:
  main:
    focus: fs-table
    children:
      - type: dock
        id: root
        edges: [top, fill, bottom]
        extents: ["cells(1)", fill, "cells(1)"]
        children:
          - type: label
            id: headline
            text: "Filesystem snapshot"
            align: center
          - type: frame
            id: table-frame
            title: Mounted filesystems
            padding: 1
            children:
              - type: table
                id: fs-table
                model: model:fs-rows
                row_key: target
                header: true
                zebra: true
                selection: row
                pin_columns: 1
                show_counts: true
          - type: status-bar
            id: status
            fields:
              - {id: source, text: "df -h every 5 s", width: flex}
              - {id: quit, text: "Ctrl+X quit", width: auto, align: right}
```

What it exercises: a scheduled command provider with a columns parser and
bounded output; a static provider; a keyed table model with bounded
retention; a provider-to-model replace binding and a provider-to-widget
scalar binding; a named command bound to `Ctrl+X`; and a dock/frame/table/
status-bar composition.

Check it before running it — `validate` runs the complete pipeline
off-terminal and executes nothing:

```sh
avui validate fs_snapshot.yaml --trust trusted
```

```text
classification: executable
required capabilities: process.execute
requested capabilities: none
valid: fs_snapshot.yaml
```

The document is classified *executable* because it declares a command
provider, which requires the `process.execute` capability. Capabilities
come from the document's *profile* (`dashboard` here) and an explicit
*trust grant*. Without `--trust trusted` the tooling stance is
`inspect-only`, which is what `validate` uses to classify without
executing.

Two no-terminal ways to see it work:

```sh
avui run fs_snapshot.yaml --safe-mode --trust trusted   # static recovery summary
avui run fs_snapshot.yaml --render-once --trust trusted # one plain-text frame
```

Safe mode reports what the application *would* construct —
`configuration: valid`, the application id, profile, classification, and
the counts of views, widgets, providers, commands, and plugins — with
`providers: disabled (2 declared)`, `terminal: not acquired`. Render-once
validates, builds the frame pipeline, and prints one plain-text frame;
live surfaces are intentionally empty there because providers are not
activated.

Run it live (either runner; both run the same document):

```sh
avui run fs_snapshot.yaml --trust trusted          # AVUI/Python
build/cpp/avui-run run fs_snapshot.yaml --trust trusted   # AVUI/C++
```

Press `Ctrl+X` to quit. The headline binds to the static provider
immediately; the table fills at the first `df` interval tick and refreshes
every 5 seconds with stable keyed rows (sort and selection survive
replaces because rows are keyed by mount point).

Ask the CLI why the layout looks the way it does:

```sh
avui explain-layout fs_snapshot.yaml
```

```text
layout: fs_snapshot.yaml
view: main  viewport: 80x24  epoch: 0  pass: 2  settled: yes
widget | requested | measured | arranged | overflow | source
root (Dock) | {"arranged_by":"root",...} | ...
```

The same gallery lives in `examples/declarative/` — seven multi-provider
dashboards (process monitor, disk usage, git activity, environment
browser, user accounts, live stream, morning briefing) documented in
[`examples/README.md`](../../examples/README.md).

### 2. Python library — providers, bindings, and a table

`examples/python/provider_table_app.py` is the minimal complete library
application: an `Application`, an async `CallableProvider` on an interval,
an inferred `Table`, a binding, and a transactional headless backend:

```python
"""Build the recovered chapter-12 provider-to-table application in code."""

from __future__ import annotations

import asyncio

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data.providers import CallableProvider
from avui.layout import Vertical
from avui.widgets import Label, Table


def build_app(backend: HeadlessBackend) -> tuple[Application, Table]:
    app = Application(id="metrics", title="Metrics", backend=backend)
    table = Table(id="cpu-table")
    table.grid_property.set(True)
    app.set_root(Vertical(Label("CPU per core"), table))

    async def sample_cores() -> list[dict[str, object]]:
        await asyncio.sleep(0)
        return [
            {"core": 0, "percent": 12.5},
            {"core": 1, "percent": 3.0},
        ]

    app.providers.add(
        "cpu",
        CallableProvider(sample_cores, interval=1.0, stale_after=3.0),
    )
    app.bind(
        source="provider:cpu.records",
        target="widget:cpu-table.rows",
    )
    return app, table


async def main() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(48, 8)))
    app, table = build_app(backend)
    runtime = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(3):
            while table.model.row_count < 2 or "12.5" not in backend.plain_text():
                if runtime.done():
                    await runtime
                await asyncio.sleep(0.01)
    finally:
        app.stop(reason="example frame captured")
    await runtime
    print(backend.plain_text().rstrip())


if __name__ == "__main__":
    asyncio.run(main())
```

Run it from a checkout with the package installed:

```sh
python examples/python/provider_table_app.py
```

```text
CPU per core
core│percent│
0   │12.5   │
1   │3.0    │
```

Note what the example does not do: no terminal is acquired, no global state
is configured, and the application stops explicitly. Constructing an
`Application` is inert; startup and shutdown are explicit operations (see
[Concepts](concepts.md)).

### 3. C++ library — headless rendering and an embedded declarative host

With `AVUI_BUILD_EXAMPLES=ON` (the default):

```sh
cmake --build build --target avui-example-headless avui-example-declarative-host
build/cpp/avui-example-headless
build/cpp/avui-example-declarative-host
```

`avui-example-headless` links `avui_core`, renders one transactional frame
through the headless backend, and prints it plus commit counters:

```text
  AVUI C++ headless example
  deterministic transaction committed
  No terminal modes were acquired.


commits=1 runs=3
```

`avui-example-declarative-host` parses an in-memory `avui.app/v1`
application and drives the embedded declarative runtime host headlessly,
rendering a framed panel. The sources are
`examples/cpp/headless_backend.cpp` and
`examples/cpp/declarative_host.cpp`; both build and their validation paths
are registered with CTest.

## Where to go next

- [Concepts](concepts.md) — the Application/View/Widget/Provider/Command
  model, the single-writer rule, lifecycle state machines, and the
  determinism boundary.
- [Usage](usage.md) — authoring declarative documents in depth, embedding
  patterns, headless testing, backends and degradation.
- [CLI reference](cli.md) — every command, flag, exit code, and JSON
  output shape of `avui` and `avui-run`.
- [Troubleshooting](troubleshooting.md) — diagnostics, broken terminals,
  crash reports, degraded environments.
- [`examples/README.md`](../../examples/README.md) — the executable
  gallery.
