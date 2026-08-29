# AVUI

A general-purpose terminal user interface (TUI) framework for rich, responsive,
data-driven text applications — usable as an embeddable library (C++17 / Python
3.11+) and as a standalone CLI runner for declarative application files.

The normative specification lives in `docs/specs/` (files 00–09 of the master
set; the set is a draft under staged review). All design decisions trace to the
ratified decision log (`D-01..D-34`) and correction register (`C-01..C-12`) in
`docs/specs/00-governance.md`.

## Repository layout

| Path | Contents |
|---|---|
| `cpp/` | AVUI/C++17+ realization (`avui_core` library) |
| `python/` | AVUI/Python 3.11+ realization (declarative loader + validation CLI) |
| `docs/specs/` | Normative specification master set |
| `docs/decisions/` | ADRs (process mandated by spec §1.2.3) |
| `scripts/` | Build / test / configure helpers |
| `examples/` | Example applications (from milestone M4) |
| `vendor/` | Dependency submodules (see below) |

## Dependencies (git submodules)

| Submodule | Used for | Consumed by |
|---|---|---|
| `vendor/confy-cpp` | Configuration management (JSON/TOML layering, dot-path access) | AVUI/C++ |
| `vendor/confy` | Configuration management | AVUI/Python |
| `vendor/cmcpd` (`libcmcp`) | Optional MCP server/client support (MCP spec 2026-07-28) | AVUI/C++, behind `-DAVUI_ENABLE_MCP=ON` |

YAML 1.2 parsing and `avui.app/v1` schema validation live in the AVUI layer on
top of confy (confy is deliberately JSON/TOML-only). Clone with submodules:

```sh
git clone --recurse-submodules <this-repo>   # or, after the fact:
git submodule update --init
```

## Build and test (C++)

```sh
scripts/configure.sh            # cmake -S . -B build
scripts/build.sh                # cmake --build build
scripts/test.sh                 # ctest + pytest
scripts/configure.sh -DAVUI_ENABLE_MCP=ON   # optional MCP module
```

CMake options: `AVUI_BUILD_TESTS` (ON), `AVUI_ENABLE_CONFY` (ON),
`AVUI_ENABLE_MCP` (OFF — per D-27 the control plane is built in but disabled by
default and independently removable).

## Milestone order

Derived from the spec's release staging (`core-1.0` → `staged-1.0` →
`optional-capability`):

- **M0 — Core substrate**: runtime queue, scopes/cancellation, scheduler +
  virtual clock, application lifecycle FSM, `avui://` addressing, state
  dimensions. *(complete)*
- **M1 — Headless rendering**: backend interface + headless backend,
  Cell/Canvas/DisplayList (`avui.display/v1`), damage/diff, frame pipeline,
  Unicode text engine, golden-test harness. *(complete)*
- **M2 — Layout + interaction**: core containers (stack/dock/overlay/scroll),
  FocusManager, input normalization, commands/keymaps, tag predicate core,
  style/theme engine. *(complete)*
- **M3 — Baseline widgets + data**: 8 baseline widgets with virtualization,
  providers + parsers + backpressure, models, bindings/transforms, built-in
  factories, and overlay-stack composition. *(complete)*
- **M4 — Declarative CLI**: `avui.app/v1` loader + validation + trust profiles,
  `avui` CLI (`validate`, `inspect`, `run`, …), real backends. *(current:
  safe YAML 1.2/JSON parsing, bounded local include composition, provenance,
  typed merge/`!append`, explicit typed interpolation, the shared generated
  JSON Schema/profile/lint artifacts, registered widget config schemas, and
  the complete inert ten-stage validation/construction-plan pipeline are
  implemented with shared C++/Python conformance corpora. Python exposes the
  first real CLI surfaces: `validate`/`check` with stable text or JSON reports,
  deterministic, idempotent `config normalize`, exact generated-artifact
  `schema` output, truthful `version` reporting, and resolved/redacted
  full-pipeline `inspect` reports. The C++ core also has the complete typed,
  layered capability-discovery seam without terminal dependencies, plus a
  separate production POSIX direct ANSI/VT backend with safe restoration,
  transactional output, normalized input, resize handling, bounded active
  probes, and a secure per-TERM cache. A backend-neutral single-writer runtime
  session now owns ordered acquisition, input/scheduler/queue cycles, frame
  deadlines, and restoration, including a real PTY path. Declarative runtime
  commands, Python curses, and Windows backend tiering remain.)*
- **M5 — Staged-1.0**: selection sets and group operations are complete;
  staged controls, surfaces, Canvas, and the complete staged container set are
  integrated: Flex, Grid, themed Frame/panel, state-preserving Tabs/ViewStack,
  and draggable, minimum-constrained SplitPane. The underspecified config-
  package surface remains gated on its unpublished wire formats.
- **M6 — Optional/deferred**: process isolation, MCP/AHP control plane,
  agent-repl profile.
