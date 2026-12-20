# Concepts

[![What reaches the terminal](../assets/diagrams/frame.svg)](../assets/diagrams/frame.png)

This guide explains AVUI's architecture and the invariants every
application lives under: the object model, execution modes, lifecycle state
machines, the single-writer rule, bounded ownership, structured failures,
determinism, and the trust/capability model. It is a plain-language
companion to `docs/specs/02-concepts-model.md` and
`docs/specs/03-runtime-architecture.md`; the specification is normative,
this guide is orientation.

## The object model in one page

| Term | Responsibility |
|---|---|
| **Application** | Owns the Backend, mounted View roots and Overlay stack, the ID index, the runtime queue, the FocusManager, the command router, providers, the binding engine, the theme resolver, diagnostics, and the cancellation scope. Constructing one is inert; the terminal is touched only by explicit startup. No singleton — many Applications can coexist in one process. |
| **View** | A logical top-level page with its own focus history, scroll/selection state, and optional route identity. At most one View is active; a View may sit beneath the Overlay stack. |
| **Overlay** | A layered subtree above normal content — dialogs, menus, notifications, modal dimming — with modality, anchoring, and z-order policy. Overlays are ordinary Widget subtrees, not a separate windowing system. |
| **Widget** | The retained UI tree's base node: identity, lifecycle hooks, reactive properties, style participation, event/command handlers, layout participation, deterministic paint into a bounded region, and semantic metadata. A mounted Widget has exactly one parent. |
| **Container** | A Widget whose job is child ownership and layout policy (stack, dock, scroll, flex, grid, tabs, split). Containers paint through the same bounded Canvas as anyone else — no rendering privilege. |
| **Provider** | A lifecycle-managed producer of data or events — static, callable, timer, file, command, stream, system, combined — independent of rendering, with an explicit state machine and freshness semantics. |
| **Model** | An observable, serializable value container consumed through Bindings: scalar/object, keyed list, selection, tree, table, or bounded append-only stream. Models hold domain state; widgets hold interaction state; the two are never conflated. |
| **Binding** | A declared relationship mapping a model or provider sample onto a widget property (or back), with direction, transforms, null/error policy, and coalescing. |
| **Command** | A semantic, namespaced action (`app.quit`, `table.sort`) with typed arguments and an enablement predicate queryable without execution. Keyboard, pointer, palette, declarative actions, and external agents converge on the same Command. |
| **Backend** | The adapter that turns normalized framework operations into terminal-specific initialization, input decoding, cell output, cursor control, and capability discovery. Widget/layout code never sees backend handles or raw escape sequences. |
| **Canvas / Cell / DisplayList / DamageSet** | The render pipeline artifacts: widgets paint into a bounded, clipped Canvas of Cells (one terminal column each, grapheme-aware width); the committed frame is a serializable DisplayList; invalidation produces a bounded DamageSet of screen rectangles. The DisplayList is a pure function of (view models, geometry, resolved styles, capabilities) — which is what makes golden tests meaningful. |
| **FocusManager** | The centralized owner of keyboard-focus state per scope, eligibility, traversal, deterministic relocation, and the single effective terminal cursor. |
| **Theme / Registry** | Themes are versioned semantic style token sets resolved through a documented cascade, with capability-selected glyphs and a non-color indicator for every color-distinguished state. Registries are typed catalogs of named factories (widgets, providers, commands, transforms, themes, backends, exporters) — declarative type names resolve only through a registry and never trigger arbitrary module import. |

## Execution modes

One semantic core serves four modes; the modes differ only in how the
application graph is supplied and whether a physical terminal is acquired —
never in event semantics or lifecycle rules.

| Mode | Graph supplied by | Terminal | Typical use |
|---|---|---|---|
| Embedded imperative | Host code through the library API | Explicit `run`/context-manager entry by the host | Embedding a TUI in a larger program |
| Standalone declarative runner | The CLI runner loads an `avui.app/v1` document | Acquired by the runner only after full validation | Zero-code dashboards and consoles |
| Hybrid | Declarative shell plus code-registered actions/providers/widgets | As per the embedding host or runner | Authored layout with programmatic behavior |
| Headless deterministic | Either of the above against the deterministic in-memory backend | None | Tests, CI, golden display lists, record/replay |

Mode equivalence is stated at the frame level: identical view models
produce identical display lists in headless and interactive modes, because
time ticks and provider deltas are admitted only as explicit frame inputs
through the runtime queue and scheduler — never as implicit side channels.
This is the determinism boundary: *inside* a frame everything is a pure
function; *outside* it, the only doors are the queue, the scheduler, and
the backend.

## The single-writer rule

Exactly one runtime context per Application writes to the terminal. Workers
— threads, executors, subprocesses, provider loops — compute, fetch, parse,
and supervise, but they never draw. The rule is enforced two ways:

1. **By construction:** public APIs never hand a terminal-capable handle to
   a worker. Widgets paint only through the bounded clipped Canvas during
   the paint phase; providers and commands receive no Backend reference;
   the frame pipeline is the only call path that reaches backend output.
2. **By assertion:** debug and test builds assert writer-context identity
   at every backend write and every runtime-queue mutation of mounted
   state; a violation fails loudly with the offending context and call
   site.

The companion concurrency rules, identical in both runtimes:

- Only the UI-writer context touches backend output (C1).
- Widget and model state is owned by one context; cross-context traffic
  passes through runtime-queue messages, never direct mutation (C2).
- No blocking call on the UI-writer context — blocking work goes to
  bounded executors, CPU-heavy or untrusted work to managed workers or
  processes (C3).
- The runtime holds no internal lock across user-code callbacks (C4).
- Signal handlers only flag or self-pipe; real handling runs later on the
  queue (C5).

In AVUI/Python the writer is the asyncio event loop and off-loop work
returns through `post_to_ui`/scoped workers; in AVUI/C++ it is the
explicit run loop with a post-to-UI operation. If you remember one rule:
*never touch a widget or the terminal from your own thread — post through
the runtime queue and let the writer apply it.*

## Lifecycle

Every Application implements an eight-state machine. The states are
wire-visible (they appear in `app.lifecycle.changed` events, diagnostics,
and control-plane inspection), so the names are stable:

```text
CREATED → VALIDATING → STARTING → RUNNING ⇄ SUSPENDED
                                   │
                                   ├──→ STOPPING → TERMINATED
CREATED/VALIDATING ──→ TERMINATED (abandon before terminal acquisition)
any non-terminal state → FAILED (cleanup still applies)
```

| State | Meaning |
|---|---|
| `CREATED` | Object exists; backend not initialized; tree and providers may be constructed/configured |
| `VALIDATING` | Configuration, registrations, and tree invariants checked outside terminal mode |
| `STARTING` | Restoration hooks installed, backend initialized, capabilities discovered, theme resolved, tree mounts, providers initialize, first frame commits |
| `RUNNING` | Input, events, providers, layout, rendering active |
| `SUSPENDED` | Terminal ownership and rendering paused (managed suspension, e.g. suspending to a shell) |
| `STOPPING` | New work rejected; tasks and providers cancelled within grace; unmount and terminal restoration proceed |
| `FAILED` | Fatal error recorded; cleanup obligations still apply |
| `TERMINATED` | Terminal restored; runtime resources released; absorbing |

Guards worth knowing as an application author:

- No terminal interaction occurs before `VALIDATING → STARTING`, which
  requires the full validation pipeline to have passed.
- `STARTING → RUNNING` requires a successfully committed first frame.
- Repeated stop requests create no new transitions; cleanup-reachable
  transitions are idempotent.
- Terminal restoration is exception-safe across every exit path — normal
  return, application exception, interrupt, termination/hangup signals,
  and partial startup failure. Diagnostics print only after restoration,
  never interleaved with raw-mode output.

When view isolation or warmth is enabled, each View additionally runs a
six-state machine (`ACTIVE`, `AVAILABLE`, `UNAVAILABLE`, `INACTIVE`, `WIP`,
`TERMINATED`) preserving focus/scroll/selection state across swaps;
otherwise Views use the simplified three-state machine.

## Bounded ownership

Queues, strings, diagnostics, tables, retained records, parser state,
histories, pending approvals, and worker pools all have explicit limits
with visible overflow behavior. When something overflows, you see it: a
counted drop, a truncation marker, an eviction entry, or a structured
overflow diagnostic — never an unbounded growth silently absorbing memory.
The declarative document makes this visible too (for example
`buffer: {capacity: 256, eviction: drop-oldest}` on a table model, or
`max_output` on a command provider).

## Structured failures

Public failures are stable, catch-compatible AVUI records — schema
`avui.error/v1` — with a code, category, bounded sanitized context, and
remediation text where appropriate. Arbitrary exception text is not
retained or displayed. Ordinary callback/plugin/provider failures are
contained at their boundary; process-fatal conditions (Python
`BaseException` classes like `KeyboardInterrupt`/`SystemExit`, native fatal
paths) are deliberately *not* swallowed. In practice this means you can
catch a typed error, read its code, and act — in either runtime, with the
same codes meaning the same things.

Validation diagnostics follow the same discipline. They carry a stable
`AVC-*` code, a `file:line:column` location, the object path in the
document, and, where useful, a suggestion:

```text
fs_snapshot.yaml:4:21: error AVC-STRUCTURE-REQUIRED: required key 'id' is missing [/views/main/children/0]
  suggestion: add 'id'
```

## Trust, profiles, and capabilities

A declarative document is an *artifact you may not trust*. The pipeline
classifies every document before anything executes:

- **Classification:** `inert` or `executable` — a document that declares
  command providers, plugins, or other sensitive surfaces is executable.
- **Profiles** (`avui.profiles/v1`): `embedded-minimal` → `core` →
  `dashboard` → `agent-repl`, plus `restricted` as the inspection floor.
  Each profile allowlists widgets, provider kinds, and capabilities
  (`process.execute`, `process.shell`, `network.http`, `plugins.load`,
  `packages.load`, `secrets.read`, `control.mcp`, `control.ahp`).
- **Trust stances:** `inspect-only` (default for tooling), `restricted`
  (the floor for `run` without a grant), `trusted` (the explicit,
  attributable grant recorded on the invocation).

The rule of thumb: running a document requires the capabilities its
profile allowlists *and* an explicit `--trust` grant; the flags
`--no-shell` hard-refuse `shell: true` regardless of grants; capability
and trust checks are re-executed at the final sensitive action, not just
at validation.

## Determinism and headless testing

Because a frame is a pure function of its inputs, AVUI applications are
testable like pure code:

- The **headless backend** renders frames transactionally into memory with
  scripted sizes and no terminal.
- The **virtual clock** replaces real time; scheduler behavior
  (intervals, retries, freshness expiry) is driven by injected ticks.
- **Golden display lists** pin exact frames; C++ and Python share corpora
  so parity is a byte-identical check.
- **Record/replay** captures the display-list stream of a real run and
  replays it without the original data sources, machine, or network — a
  rendering bug ships as a file that reproduces the exact frame.

The [Usage](usage.md) guide shows these in practice.

## Where the rules live

- Object model and canonical naming: `docs/specs/02-concepts-model.md`
  (Table 3.1).
- Modes, single-writer, lifecycle FSMs, queue/scopes/scheduler:
  `docs/specs/03-runtime-architecture.md`.
- Rendering, layout, input: `docs/specs/04-rendering-layout-input.md`.
- Data — providers, parsers, models, bindings:
  `docs/specs/06-data-command-sources.md`.
- Declarative pipeline and CLI contract:
  `docs/specs/07-declarative-cli.md`.
- Trust/capability/security: `docs/specs/14-quality-security-portability.md`.

## Focus traversal

Focusable widgets are walked in traversal order — explicit `tab_index` ascending first, then declaration order — and plain Tab/Shift+Tab are framework default bindings (`focus.next`/`focus.previous`), so every base view traverses without per-surface wiring. When the focused widget loses eligibility, focus relocates to the next eligible widget in the same traversal order with wrap. See the [keyboard & input guide](keyboard-input.md) for the full model, including the F10/F12 reserved emergency chords.
