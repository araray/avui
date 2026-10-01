# AVUI

**A general-purpose terminal UI framework for rich, responsive,
data-driven text applications** — usable as an embeddable library
(C++17 / Python 3.11+) and as a standalone CLI runner for declarative
application files.

Build one document, run it on both engines:

```sh
$ avui run hello.yaml --render-once
AVUI is running
Loading…
[Quit]

$ ./build/cpp/avui-run run hello.yaml --render-once      # same file, native engine
AVUI is running
Loading…
[Quit]
```

Or embed it as a library:

```python
from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size

app = Application(id="demo", backend=HeadlessBackend(HeadlessConfig(size=Size(40, 6))))
app.set_root(Label("Hello, terminal."))
app.stop(0, reason="done")
app.run()
```

## Why AVUI

| | |
|---|---|
| **One spec, two runtimes** | C++17 and Python 3.11+ realizations with byte-stable shared corpora, goldens, and a cross-runtime parity gate |
| **Declarative or code** | Ship an `avui.app/v1` YAML/JSON document, embed the C++/Python library, or mix both |
| **Bounded by construction** | Queues, strings, diagnostics, tables, records, and histories all carry explicit limits with visible overflow behavior |
| **Single-writer discipline** | All live UI mutation happens on one writer thread; off-thread work returns through a bounded application queue |
| **Structured failures** | Stable, catch-compatible error records with codes, safe bounded context, and actionable remediation — never bare exceptions at the public boundary |
| **Deterministic headless testing** | Virtual clocks, golden display lists, record/replay, and 20 acceptance-scenario families run green in CI-free environments |
| **Agent-native** | Transcript/composer/approval/tool-inspector/diff widgets, the `avui.control/v1` consent plane, and MCP + AHP protocol adapters |
| **Honest capability truth** | Builds advertise only implemented behavior; capability profiles say what is and isn't in your build |
| **Portable degradation** | truecolor → 256 → 16 → 8 → mono ladder, `TERM=dumb`/`NO_COLOR` honored, `CLICOLOR_FORCE` supported, render-once everywhere | 
| **Three verified hosts** | Linux x86_64 + aarch64 first-class; Windows builds green on MSVC and clang-cl (99.8% of the native suite) with [vcpkg](docs/guides/windows-development.md); macOS post-v1 |

## Showcase

One deterministic frame, every surface composed — keyed table, dependency-ordered
task graph, unified-diff review, gauges, status bar (from
[`examples/python/showcase.py`](examples/python/showcase.py); the same
composition works from a declarative document):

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
+ SLOs ---------------------------------------------------------------+|| hunk 1/1                                     |
|                                                                     ||| a/rollout/plan.yaml → b/rollout/plan.yaml    |
| #########################fleet CPU 64% 64#------------------------- ||| @@ -12,9 +12,12 @@ stages:                   |
|                                                                     |||     12 │     - name: migrate                 |
|                                                                     |||     13 │       shards: [1, 2, 3]             |
| ##################served 121k qps (of 180k) 67.2------------------- |||     14 │       verify_after: true            |
|                                                                     |||        │ +   - name: migrate-canary          |
| ###################error budget 11% remaining 89###########-------- |||        │ +     shards: [7]                   |
|                                                                     |||        │ +     observe_ms: 30000             |
|                                                                     |||                                              |
+---------------------------------------------------------------------+|+ 1 file · +3 −1 · hunk navigation bounded ----+
mission control 4 model surfaces · 0 live providers                                                 headless transaction
```

Live-system and agent-console variants — the full gallery with run commands:
[examples](examples/README.md).

## Quick start

**Declarative** (both engines, zero application code):

```sh
scripts/configure.sh && scripts/build.sh    # C++ build (once)
./build/cpp/avui-run run examples/hello.yaml                      # interactive
./build/cpp/avui-run run examples/hello.yaml --render-once       # pipe-safe frame
./build/cpp/avui-run explain-layout examples/hello.yaml --format json
```

```sh
pip install ./python                            # or: pip install -e './python[dev]'
avui run examples/hello.yaml --render-once     # same documents, Python engine
avui validate examples/declarative/live_stream.yaml --trust trusted
avui doctor                                     # environment and degradation report
```

**Reference applications** — 13 complete, tested apps under
`examples/reference/`: system dashboard, log viewer, process viewer,
declarative dashboard, admin console, hybrid application, custom
widget/plugin, headless test suite, agent chat harness, interactive
REPL, approval flow, tool inspector, and diff review. Each has one run
command per language, a headless test, and inline documentation.

**First substantial app in each style** — see the
[getting started guide](docs/guides/getting-started.md): a live
`df` dashboard built three ways (declarative document, Python
provider→table, C++ example binaries), every command verified.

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
| Generated references | [docs/reference/](docs/reference/) — config, widgets, data, commands, Python & C++ API surfaces | |
| One-page cheat sheet | [quick reference](docs/reference/quick-reference.md) — commands, keys, schema keys, degradation ladder |
| Develop on Windows | [windows development](docs/guides/windows-development.md) — toolchains, vcpkg, test matrix |
| Normative specification | [docs/specs/](docs/specs/) (files 00–16) · consolidated: [avui-specification.md](docs/consolidated/avui-specification.md) |
| Design decisions | [docs/decisions/](docs/decisions/) — ADR-0001…0012 |

## Repository layout

| Path | Contents |
|---|---|
| `cpp/` | AVUI/C++17+ realization (`avui_core`, `avui_config`, `avui_terminal`, `avui_adapters`, `avui_c` C ABI, `avui-run` CLI) |
| `python/` | AVUI/Python 3.11+ realization (library + `avui` CLI) |
| `bindings/` | Rust, Go, C#, Swift bindings and the pure-Go host client |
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

Verification status (local, CI-free by owner policy; see
[the Windows guide](docs/guides/windows-development.md) for the Windows
matrix): native suite 2207/2207 on Linux x86_64 · 2222/2226 on Windows
(MSVC) with the remainder documented · Python suite 3160+ passed on both
· 20 acceptance-scenario packs green · all four language bindings
compiler-verified (Rust, Go, C#, Swift) · shared corpora byte-stable
across runtimes.

## Dependencies (git submodules)

| Submodule | Used for | Consumed by |
|---|---|---|
| `vendor/confy-cpp` | C++ configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/confy` | Python configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/cmcpd` (`libcmcp`) | Reserved dependency for future MCP server/client support | Not consumed until the file-10 control contract and AVUI adapter exist |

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

The [example gallery](examples/README.md) includes command-driven
declarative dashboards, standalone C++/Python library consumers, and
the thirteen
[reference applications](examples/README.md#reference-applications-reference)
(Table 16.14). The [progress matrix](docs/progress_matrix.md) tracks
every canonical requirement (670 IDs) with per-requirement evidence;
the [release journal](docs/release-journal.md) records gate history
and the honest state of deferred work.

## License

See the project's licensing terms as recorded in the specification's
governance file ([docs/specs/00-governance.md](docs/specs/00-governance.md)).
