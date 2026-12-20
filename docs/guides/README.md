# AVUI user guides

[![A cat astronaut waves from the Cosmos scene in the Sul examples](../assets/screens/cosmos.png)](../../examples/sul/README.md)

Start with the [gallery](gallery.md), then find a single control in the
[illustrated component manual](../reference/components.md). The guides
describe the programs in the checkout. The [specifications](../specs/)
describe obligations, including features still being implemented.

### Follow one control through the library

Open the [frame example](../reference/components.md#frame) and compare
the two constructors with its screenshot. Change “Vinyl club” to a longer
title and rerun the example. Try a different padding value. Check which
cells belong to the border and which belong to the child, then follow
[painting and commit](architecture.md#5-trace-paint-commit-and-repair).
The [capture instructions](gallery.md#refresh-the-component-screenshots)
show how to compare a new frame with the published page.

## Guide index

| Guide | Contents |
|---|---|
| [YAML gallery](yaml-gallery.md) | Launch a Linux dashboard, cross the Guaíba, edit a mixtape and address controls by tag or ID |
| [Architecture](architecture.md) | Follow one input and a provider sample through the implementation, with a map of code ownership |
| [Gallery](gallery.md) | Three interactive pixel-art scenes, the waterfront, captured example frames and animations |
| [Recipes](recipes.md) | Change a binding, diagnose an empty view, test an off-thread update and compare engines |
| [Verification](testing.md) | Run both example clients, separate a state failure from a rendering failure, review goldens |
| [Getting started](getting-started.md) | Choosing between the declarative runner, AVUI/C++, and AVUI/Python; installing (minimal and full); building your first substantial application in each mode |
| [Concepts](concepts.md) | Architecture and invariants: the Application/View/Widget/Provider/Command model, execution modes, lifecycle state machines, the single-writer rule, bounded ownership, structured failures, determinism, and the trust/capability model |
| [Usage](usage.md) | Authoring declarative applications, embedding AVUI as a library (C++ and Python), lifecycle and single-writer rules in practice, headless testing, backends and degradation |
| [Keyboard & input](keyboard-input.md) | Chord grammar, binding layers, focus traversal, pointer input, reserved emergency chords |
| [CLI reference](cli.md) | The complete command-line surface of both entry points (`avui` and `avui-run`): commands, flags, exit codes, and JSON output shapes |
| [Troubleshooting](troubleshooting.md) | Common diagnostics, broken terminals, crash reports, degraded environments, and where state lives |
| [Persistence](persistence.md) | Snapshot/export/record/replay, time travel, and the audit chain |
| [Plugins](plugins.md) | The nine registry kinds: manifests, discovery, trust, lifecycle, dependency injection, and packaging |
| [Observability](observability.md) | Logs, metrics, traces, doctor, the debug overlay, and the inspector |
| [Security](security.md) | Threat model and non-protections, trust postures, grants/consent, redaction, resource bounds, and stdio discipline |
| [Portability](portability.md) | Backend and platform matrix, the color/terminal degradation ladder, and geometry limits |
| [Windows development](windows-development.md) | The verified Windows setup: VS 2026 + clang-cl toolchains, vcpkg dependencies, the test matrix and its honest remainder, and the porting rules the tree follows |
| [Migration](migration.md) | Migrating original AVUI and both AVUI2 dialects, unsafe-command quarantine, and manual review |
| [Embedding C++](embedding-cpp.md) | Linking, the application object, backends and TerminalSession, CMake options |
| [Python package](python-package.md) | Package topology, typing, async/sync duality, package data, version window |
| [ABI and bindings](abi-bindings.md) | The stable C facade, Rust/Go/C#/Swift bindings, the out-of-process host |
| [Protocols](protocols.md) | MCP and AHP enablement, transports, security posture, declared differences |
| [Agent harness](agent-harness.md) | The agent widget set, sessions, approvals, and the reference apps |

Companion documents outside this directory:

- [`docs/reference/`](../reference/) — generated reference documentation
  (configuration, widgets, data/providers, commands, and the classified
  Python and C++ API surfaces) rendered from the committed manifests and
  normative schema, with drift tests keeping it current.
- [`examples/README.md`](../../examples/README.md) — the executable
  example gallery (declarative dashboards, Python and C++ library
  programs).
- [`docs/portability.md`](../portability.md) — degraded-environment behavior
  in depth (color/terminal ladder, geometry limits, pipes).
- [`docs/crash_recovery.md`](../crash_recovery.md) — crash reports, safe
  mode, and terminal restoration.
- [`docs/config_migration.md`](../config_migration.md) — migrating legacy
  AVUI/AVUI2 configuration documents.
- [`docs/python_errors.md`](../python_errors.md),
  [`docs/python_workers.md`](../python_workers.md), and
  [`docs/python_api_surface.md`](../python_api_surface.md) — Python-side
  details.
- [`docs/repl_adapter_plugins.md`](../repl_adapter_plugins.md) — optional
  REPL adapter plugins.

Explore the [thirteen reference applications](../../examples/README.md#reference-applications)
for larger examples of these contracts working together.
