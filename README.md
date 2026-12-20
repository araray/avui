<p align="center">
  <a href="branding/README.md"><img src="branding/logo/avui-trama-woven.png" alt="AVUI · Trama, a sunset woven into a gaúcho riding scene" width="460"></a>
</p>

# AVUI

Build terminal interfaces with **C++17**, **Python 3.11+**, or a shared
YAML or JSON application document. AVUI brings together keyboard and
pointer input, layout in terminal cells, live data, commands, agent
surfaces and a headless backend for deterministic tests.

[Documentation](docs/README.md) · [35 components with code](docs/reference/components.md) · [Gallery](docs/guides/gallery.md) · [Printable card](docs/reference/card/avui.pdf) · [Trama identity](branding/identity/avui-trama.pdf)

## Showcase

[![Pampa, an interactive AVUI screen with a smiling capivara, a bergamota and an afternoon in the hills](docs/assets/screens/pampa.png)](examples/sul/README.md)

| Baile · a record shop | Cosmos · choose a destination |
|---|---|
| [![Baile animating its spectrum](docs/assets/animation/baile.gif)](examples/sul/README.md) | [![Cosmos with a waving cat in a spacesuit](docs/assets/animation/cosmos.gif)](examples/sul/README.md) |

[Play all three](examples/sul/README.md) in either language. These scenes
draw their own artwork with foreground and background colors in half-block
cells. For built-in controls, browse the [component manual](docs/reference/components.md).
Each entry has Python, C++ and YAML tabs in the [offline edition](docs/reference/components.html).

## Run a screen from YAML

[![Farol, live Linux readings beside the Guaíba sunset](docs/assets/screens/farol.png)](docs/guides/yaml-gallery.md)

[Farol](examples/declarative/farol.yaml) draws the waterfront and updates
its controls with three Bash programs. Inspect the file before granting
trust. Use the installed CLI or substitute `build/cpp/avui-run`.

```sh
avui explain-layout examples/declarative/farol.yaml --widget '.meter'
avui run examples/declarative/farol.yaml --trust trusted --theme sul --colors truecolor --no-persist
```

Use a 100 × 28 UTF-8 terminal on Linux and press F10 to quit. The
[YAML gallery](docs/guides/yaml-gallery.md) also has an interactive ferry
ticket, a mixtape editor and a guide to using tags for styling, layout
queries and shortcuts. Try [Arco’s festival programme](examples/declarative/studio/arco.yaml)
for an offline mix of Markdown, badges and charts. [Pulso](examples/declarative/live_stream.yaml)
changes color when a sample crosses 80 percent. [Ramo](examples/declarative/git_activity.yaml)
uses the same Table as the library examples to color Git status codes.
The [cell styling guide](docs/guides/yaml-gallery.md#color-a-value-before-formatting-it)
shows how to match text, numbers and missing fields.

[![Arco festival programme, shoreline skyline, signal, ticket meters and evening sets](docs/assets/screens/arco.png)](docs/guides/yaml-gallery.md#arco)

## Quick start

From the checkout, use a virtual environment and install the local package.
The examples assume a POSIX shell. Windows users can follow the
[Windows build guide](docs/guides/windows-development.md).

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ./python
avui validate examples/hello.yaml
avui run examples/hello.yaml --render-once
```

The first three visible lines are `AVUI is running`, `Loading…` and
`[Quit]`. The placeholder is intentional. One-shot rendering paints the
initial tree without starting providers. Use `avui run examples/hello.yaml`
on a terminal to activate the binding. Press **Ctrl+X** to exit that example.

```sh
python examples/components/gallery.py table
python docs/demos/handoff.py
python examples/sul/sul.py pampa --live
```

Sul needs a UTF-8 truecolor terminal at least 108 × 36 cells. Press
**1–3** to switch scenes, **a** or **d** to select, **Space** to pause
and **q** to leave. For a terminal-free experiment, the handoff program
asserts that a callback posted from another thread updates the label on
the UI writer.

### Run the same document natively

Install CMake 3.20+, a C++17 compiler, a Python 3 interpreter,
nlohmann_json 3.11+ and yaml-cpp 0.7+. See the [build guide](docs/guides/getting-started.md)
for test dependencies and optional backends.

```sh
cmake -S . -B build
cmake --build build --parallel 2
build/cpp/avui-run run examples/hello.yaml --render-once
build/cpp/avui-run explain-layout examples/hello.yaml --widget '#greeting'
cmake --install build --prefix "$PWD/build/prefix"
cmake -S examples/components -B build/components -DCMAKE_PREFIX_PATH="$PWD/build/prefix"
cmake --build build/components
build/components/gallery table
```

For an embedded host, start with the [installed C++ consumer](docs/demos/native/main.cpp)
or [Python provider table](examples/python/provider_table_app.py).
The [embedding guide](docs/guides/embedding-cpp.md) explains which objects
must outlive a terminal session.

## Why AVUI

[![One document is consumed by two implementations](docs/assets/diagrams/architecture.svg)](docs/assets/diagrams/architecture.png)

- **Inspect before running.** Follow references and layout decisions without
  opening a terminal. Review executable providers and permission requests
  before granting trust to a document.
- **Keep the UI responsive.** Return work to one writer through a bounded
  queue. Test for delivery and visible output separately.
- **Reproduce a frame.** Fix the viewport and virtual clock, inspect the
  committed cells, and replay a recording in either runner.
- **Build gradually.** Begin with a label, compose a layout, add a keyed
  model and expose commands through multiple input paths. The [recipes](docs/guides/recipes.md)
  show where to look when the rendered result differs from the model.

## Documentation map

| Want to… | Read |
|---|---|
| Get started / first app | [getting-started](docs/guides/getting-started.md) |
| Understand the model | [concepts](docs/guides/concepts.md) |
| Run and embed apps | [usage](docs/guides/usage.md) · [embedding C++](docs/guides/embedding-cpp.md) |
| Master the CLI | [cli reference](docs/guides/cli.md) — every command, flag, exit code, JSON shape |
| Keyboard, focus, chords | [keyboard & input](docs/guides/keyboard-input.md) |
| The Python package | [python package](docs/guides/python-package.md) |
| ABI and language bindings | [abi & bindings](docs/guides/abi-bindings.md) — C ABI, Rust/Go/C#/Swift, host |
| MCP / AHP adapters | [protocols](docs/guides/protocols.md) |
| Build agent harnesses | [agent harness](docs/guides/agent-harness.md) |
| Persistence / replay | [persistence](docs/guides/persistence.md) |
| Plugins | [plugins](docs/guides/plugins.md) |
| Observability | [observability](docs/guides/observability.md) |
| Security | [security](docs/guides/security.md) |
| Portability / degradation | [portability](docs/guides/portability.md) |
| Migrate legacy configs | [migration](docs/guides/migration.md) |
| Troubleshoot | [troubleshooting](docs/guides/troubleshooting.md) |
| Generated references | [docs/reference/](docs/reference/) — config, widgets, data, commands, Python & C++ API surfaces |
| Desk reference | [quick reference](docs/reference/quick-reference.md) — commands, keys, schema keys, degradation ladder |
| Develop on Windows | [windows development](docs/guides/windows-development.md) — toolchains, vcpkg, test matrix |
| Normative specification | [docs/specs/](docs/specs/) (files 00–16) · consolidated: [avui-specification.md](docs/consolidated/avui-specification.md) |
| Design decisions | [docs/decisions/](docs/decisions/) — ADR-0001…0013 |

## Repository layout

| Path | Contents |
|---|---|
| `cpp/` | AVUI/C++17+ realization (`avui_core`, `avui_config`, `avui_terminal`, `avui_adapters`, `avui_c` C ABI, `avui-run` CLI) |
| `python/` | AVUI/Python 3.11+ realization (library + `avui` CLI) |
| `bindings/` | C, Rust, Go, Java, Node, Free Pascal, C#, Swift and the pure-Go host client |
| `docs/specs/` | Normative specification master set (17 files) |
| `docs/decisions/` | ADRs (process mandated by spec §1.2.3) |
| `docs/guides/` | User guides (linked above) |
| `docs/reference/` | Generated reference documentation (drift-gated) |
| `examples/` | Gallery dashboards + the 13 reference applications |
| `scripts/` | Build / test / configure / generator helpers |
| `tests/` | Shared cross-runtime corpora, acceptance packs, goldens |
| `vendor/` | Dependency submodules (see below) |

## Build and test

```sh
scripts/configure.sh            # cmake -S . -B build
scripts/build.sh                # cmake --build build
scripts/test.sh                 # ctest + pytest
```

CMake options: `AVUI_BUILD_TESTS` (ON), `AVUI_BUILD_EXAMPLES` (ON),
`AVUI_BUILD_ANSI_VT` (ON), and `AVUI_BUILD_ADAPTERS` (OFF — MCP/AHP
adapter library; minimal builds contain no adapter code and their
capability profiles say so). Disabling ANSI/VT removes only interactive
terminal acquisition: `avui-run` still builds with validation, safe
mode, render-once, layout explanation, and doctor support. The retired
`AVUI_ENABLE_CONFY` option is rejected because AVUI's canonical
configuration pipeline does not use `confy-cpp`. There is no
`AVUI_ENABLE_MCP` option; the MCP and AHP adapters (spec 10/11) are
implemented but opt-in at build time via `AVUI_BUILD_ADAPTERS`.

For isolated checks and complete suite commands see
[verification](docs/guides/testing.md). The binding fixtures require native
staging before first use. Check both failed and skipped cases on your host.

## Dependencies (git submodules)

| Submodule | Used for | Consumed by |
|---|---|---|
| `vendor/confy-cpp` | C++ configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/confy` | Python configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/cmcpd` (`libcmcp`) | Reference checkout for MCP | The CMake adapter target is gated by `AVUI_BUILD_ADAPTERS` |

The source-aware YAML 1.2/JSON `avui.app/v1` pipeline is implemented
directly in AVUI. C++ links `yaml-cpp` and `nlohmann_json` directly,
and the Python wheel has no local-path dependency. The two `confy`
checkouts are retained only as development references. Clone with
submodules:

```sh
git clone --recurse-submodules <this-repo>   # or, after the fact:
git submodule update --init
```

## Examples and implementation status

The [example catalog](examples/README.md) includes thirteen
[reference applications](examples/README.md#reference-applications)
and paired component programs. The [progress matrix](docs/progress_matrix.md)
covers **798 canonical requirements**. The
[release journal](docs/release-journal.md) records dated evidence.
Version `0.0.0` identifies a development checkout. Check build identity
and the active backend before comparing two installations.

## License

See the project's licensing terms as recorded in the specification's
governance file ([docs/specs/00-governance.md](docs/specs/00-governance.md)).
