# Example coverage inventory

[![A widget receives its rectangle](assets/diagrams/widget.svg)](assets/diagrams/widget.png)

> This is a dated engineering inventory. For current examples see the [live catalog](../examples/README.md), [35-widget manual](reference/components.md) and [Sul](../examples/sul/README.md).

**Task:** B07-R0 (audit and map the existing example gallery)
**Base commit:** `9a8b730874cfe268bb23139b400c73c03981ac46`
**Audit date:** 2026-09-27
**Governing requirements:** AVUI-DOC-012, AVUI-DOC-013 ([file 15, §16.4.1]),
AVUI-OBS-021 and AVUI-MAINT-003 local portion ([file 13, §14.4.5]).

This document is the example coverage inventory required by batch B07 task R0.
It maps every checked-in example — declarative documents, Python programs, and
C++ programs — to the reference application set of Table 16.14, to the
acceptance scenario families of Table 16.6, to the requirement rows that
already cite the examples, to their execution commands and headless
capability, and to the missing language/surface per reference application. It
identifies code that R1–R3 can reuse, without claiming that a single-command
table or a single-frame script is a complete reference application. It also
records the public-installed-API audit result and the example index defects
found on the way.

Normative pointer (worth recording because the batch card mislocates it):
**Table 16.14 lives in `docs/specs/15-acceptance-roadmap-migration.md` §16.4.1**
— the file named `15-*` owns chapter 16 sections. `docs/specs/16-appendices.md`
contains no Table 16.14.

Per-ID traceability accounting is not this document's job (T1 owns the 669-ID
ledger). Requirement IDs are cited below only where a progress-matrix row
already names the example as evidence; everywhere else the mapping names the
spec chapter/family so T1 can do exact per-ID accounting later.

## 1. Inventory at a glance

| Gallery part | Count | Files | Registered verification |
|---|---|---|---|
| Declarative documents | 8 | `examples/hello.yaml` + 7 dashboards in `examples/declarative/` | `python/tests/test_examples.py` (schema validate + composition guarantees); native CTest `example_declarative_*` (explain-layout) when `avui-run` is built |
| Python programs | 28 scripts + 1 example-local package | `examples/python/*.py`, `examples/python/avui_worker_example/` | `python/tests/test_examples.py` runs every script as a clean-subprocess consumer |
| C++ programs | 12 | `examples/cpp/*.cpp` | CTest `example_cpp_*` (built by default, `AVUI_BUILD_EXAMPLES=ON`) |

All 48 gallery units (8 declarative documents, 28 Python scripts, 12 C++
programs; the `avui_worker_example` package is exercised through its two
consuming scripts) were executed headlessly on this machine during this audit
(section 9). The CLI `record`/`replay` paths now run terminal-free in
both runtimes (headless capture per ADR-0003 §6); interactive scrub is the
one path that still acquires a terminal, and it is documented as such.

## 2. Declarative gallery

All documents are `avui.app/v1`, use argv command providers with explicit
`timeout`/`stale_after`/bounded buffers (no `shell: true` anywhere), and are
gated behind `--trust trusted` for the dashboards because command providers
are executable content. Every dashboard has ≥3 independent providers, ≥2
provider-backed data surfaces, ≥10 widgets, ≥2 data-surface widget types and
≥2 container types — enforced by `test_declarative_gallery_has_distinct_commands_and_layouts`.

Execution commands (verified in section 9; note the native-CLI correction in
section 8.1):

| Document | Verified commands (native runner) | Verified commands (Python CLI) |
|---|---|---|
| all 7 | `build/cpp/avui-run run <f> --render-once` (frame, providers inert); `avui-run validate <f> --trust trusted --format json`; `avui-run explain-layout <f> --format json`; `avui-run run <f> --safe-mode` (inert recovery summary) | `avui run <f> --render-once`, `avui validate <f> --trust trusted --format json`, `avui explain-layout <f> --format json`, `avui run <f> --safe-mode` |
| dashboards (live) | `avui-run run <f> --trust trusted` — interactive; needs a TTY | `avui run <f> --trust trusted` — interactive |

Headless capability: **full** for validate/explain-layout/safe-mode
render-once paths in both runners; interactive live mode requires a terminal
by design (structured `BackendError` when stdin/stdout are not terminals).

| Document | Composition (providers → surfaces) | Closest Table 16.14 app | Scenario families |
|---|---|---|---|
| `hello.yaml` | static provider → Label/Button in a Stack; quit command + Ctrl+X keymap | Declarative dashboard (starter) | AC-CONFIG (AC-06, AC-19) |
| `declarative/process_monitor.yaml` | `ps` columns parser → keyed Table (replace, selection, pin, zebra); `/proc/meminfo` via python3 JSON → scalar → ProgressBar (path transform + range validate); `who` → keyed-list → ListView; Dock/Split/Stack/Frame/StatusBar | System dashboard, Process viewer | AC-CONFIG, AC-DATA (AC-04, AC-07) |
| `declarative/disk_usage.yaml` | `df`/`du`/`findmnt` Tables + `statvfs`-via-python3 scalar ProgressBar; nested Splits | System dashboard | AC-CONFIG, AC-DATA |
| `declarative/git_activity.yaml` | `git log`/`git status` Tables, `git branch` ListView, tree model (repository TreeView); Dock+Grid+Stack | Declarative dashboard, Process viewer (tree variant) | AC-CONFIG, AC-DATA |
| `declarative/environment_browser.yaml` | `env`/`locale`/`uname` Tables + PATH reader keyed-list; Flex+Grid+Split | Declarative dashboard | AC-CONFIG, AC-DATA |
| `declarative/user_accounts.yaml` | `getent passwd`/`getent group` Tables + `who` ListView | Declarative dashboard | AC-CONFIG, AC-DATA |
| `declarative/live_stream.yaml` | 3 concurrent finite python3 JSONL `command-stream` providers (240/150/80 ticks, `stderr: capture`, bounded drop-oldest buffers); append Table + upsert Table + stream TextView + scalar ProgressBar fan-out | Log viewer (closest existing), System dashboard | AC-CONFIG, AC-DATA, (AC-SEC posture via trust gating) |

Requirement citations already in the matrix: the gallery as a whole is the
evidence named by **AVUI-CLI-015** (optional generation tooling aside) and
falls under **AVUI-DOC-012/013** coverage accounting. The declarative
pipeline requirements it exercises belong to the file-07 `AVUI-CFG-*` and
file-12/file-03 CLI families; T1 does exact per-ID splits.

## 3. Python library examples

Run form (verified): `PYTHONPATH=python python examples/python/<script>.py`
from the repository root, or installed-package form via the example tests.
All 28 scripts run headlessly and exit 0 (section 9). Every script imports
only the public `avui` package plus the example-local `avui_worker_example`
package (section 8.2).

| Script | Public API demonstrated | Closest Table 16.14 app | Scenario families | Cited requirement row |
|---|---|---|---|---|
| `headless_backend.py` | HeadlessBackend transaction, styled runs, inspection | Headless test suite | AC-RENDER (AC-02) | — (render backend family, file 04) |
| `provider_fanout.py` | ProviderManager, Static/Timer providers, subscriptions, virtual clock | System dashboard (data plane) | AC-DATA (AC-04) | — (file 06 family) |
| `provider_table_app.py` | High-level `Application`+DOM, async CallableProvider, native binding, inferred Table columns | Process viewer (minimal) | AC-DATA (AC-04, AC-07) | file-12 worked-example recovery (AGENTS_CONTEXT; chapter-12 example) |
| `scoped_blocking_work.py` | `app.workers.run_blocking`, bounded worker/queue config, off-loop I/O | Hybrid application (work offload) | AC-DATA | **AVUI-PY-012** |
| `scoped_cpu_work.py` | `app.workers.run_cpu`, process isolation, safe-value JSON protocol | Hybrid application (work offload) | AC-DATA, AC-SEC (bounds) | **AVUI-PY-013** |
| `foreign_thread_updates.py` | `post_to_ui`/`call_in_loop`, weak targets, bounded admission, writer delivery | Hybrid application (embedding) | AC-DATA, AC-INPUT | **AVUI-PY-014** |
| `system_dashboard.py` | 5 native `SystemProvider` snapshots → Dock/Split/Stack/Frame/ProgressBar/ListView/StatusBar composition, transactional headless frame | **System dashboard** (Python side) | AC-RENDER, AC-DATA, AC-PERF | **AVUI-CLI-015** (named in row) |
| `command_registry.py` | Typed commands, arg validation, invocation, correlation | Admin console (command plane) | AC-INPUT | — (file 08 command family) |
| `tag_queries.py` | TagIndex, query planning, compiled selectors, dependency-driven derived tags; custom `MetricTable` Widget subclass | Custom widget/plugin (partial) | AC-TAGS (AC-09) | — (file 08 tags family) |
| `agent_diff_review.py` | AgentDiffModel/AgentDiffView, inline and side-by-side projections, changed spans, inspection | **Diff review** (Python side, model/view only) | AC-AGENT (AC-12) | **AVUI-AGT-001…002** (grouped row) |
| `agent_task_graph.py` | AgentGraph nine-node DAG, semantic cursor command, frozen tag selection, capability-checked batch retry, host policy service | Tool inspector-adjacent (task graph is file-09 surface) | AC-AGENT, AC-TAGS | **AVUI-AGT-015** |
| `operations_palette.py` | OperationsPaletteCatalog/binding over commands+aliases+providers+widgets, typed argument entry, sensitive redaction, ApprovalRegistry + AuditLog correlation, capability-gated invocation | **Interactive REPL** (palette surface), **Approval flow** (partial) | AC-AGENT, AC-INPUT, AC-SEC (AC-08 redaction) | **AVUI-AGT-023** |
| `runtime_event_channels.py` | DeclarativeRuntimeHost (providers inactive), ChannelHub lifecycle-scoped selectors, event journal | Hybrid application (declarative host + code observation) | AC-CONFIG, AC-INPUT | **AVUI-CLI-015** (named in row) |
| `view_lifecycle.py` | Six-state View machine, atomic switching, guarded WIP timeout, worker-death projection, retained focus/scroll/selection/filter | Hybrid application (view state) | AC-RECOVERY (AC-01 semantics, state machine level) | — (file 03 view-machine family) |
| `widget_worker_dashboard.py` | Qualified-name widget-worker registry/submit/counters, lane-2 delivery, headless painted dashboard | Custom widget/plugin (worker contract) | AC-DATA | **AVUI-PY-013** (facility) / AVUI-CLI-015 row cites the worker dashboard |
| `avui_worker_example/functions.py` | Example-local importable pure-JSON worker (`summarize_series`) used by two scripts | (support package, not an app) | — | — |

## 4. C++ examples

| Program | Public API demonstrated | Closest Table 16.14 app | Scenario families | Registration |
|---|---|---|---|---|
| `examples/cpp/headless_backend.cpp` | Link `avui_core`; HeadlessBackend transaction, styles, plain text, inspection | Headless test suite | AC-RENDER (AC-02) | CTest `example_cpp_headless`; built by default via `AVUI_BUILD_EXAMPLES` |
| `examples/cpp/declarative_host.cpp` | `avui_config`: parse in-memory source, build construction plan, DeclarativeRuntimeHost on headless backend, run_cycle, shutdown | Hybrid application (embedded declarative host) | AC-CONFIG | CTest `example_cpp_declarative_host` |

Supporting (test, not gallery): `cpp/tests/package/consumer/main.cpp`
consumes only installed headers (`avui/config/schema.hpp`,
`avui/core/geometry.hpp`) through the installed CMake package — evidence for
the "installed public API" claim, registered as `package_cpp_install_consumer`
under `AVUI_INSTALL`.

Native verification for the gallery: the six declarative dashboards are each
registered as CTest `example_declarative_<name>` running `avui-run
explain-layout <f> --format json` (see `cpp/CMakeLists.txt`), which this audit
re-executed manually for all six (section 9).

## 5. Table 16.14 coverage matrix

The thirteen reference applications of [file 15, §16.4.1] against what exists
today. "Reusable today" names concrete files; the R-task column names the B07
owner that must assemble the full application. Coverage verdicts:

- **Absent** — no example exercises the app's primary surfaces.
- **Partial** — real reusable code exists, but the app as specified (state
  handling, both languages, scenario-family declaration, headless test) is not
  assembled by any single example.
- **Strong** — an existing example family already demonstrates most of the
  app's slice end to end, but still needs consolidation, scenario-family
  declaration, and per-app headless tests to satisfy AVUI-DOC-012/013.

| # | Table 16.14 application | Coverage | Reusable today | Missing language / surface | Owning task |
|---|---|---|---|---|---|
| 1 | System dashboard | Partial | `system_dashboard.py` (Python, 5 providers, multi-surface); `process_monitor.yaml`/`disk_usage.yaml` (declarative gauges/progress, scheduling intervals, stale windows) | C++ program entirely; sparkline/gauge widget usage (sparkline exists only as hand-drawn runs in `widget_worker_dashboard.py`); explicit freshness-state presentation (stale/degraded UI) | R1 |
| 2 | Log viewer | Partial | `live_stream.yaml` (stream model, append/upsert, bounded drop-oldest buffers, follow TextView, multi-provider fan-out) | C++ program; regex filtering with budgets; virtualization at log scale; export surface; AC-SEC export-scope handling | R1 |
| 3 | Admin console | Absent | `command_registry.py` (command plane only); widget library `form_controls`/`dialog` exist unexercised by examples | Both language programs: forms, dialogs, confirmations, keymaps, focus scopes | R2 |
| 4 | Process viewer | Partial | `process_monitor.yaml` (keyed Table with row selection/pinning); `provider_table_app.py` (provider→Table binding) | C++ program; interactive sorting/filtering; slow-probe cancellation; selection stability under refresh is implied by keyed models but not demonstrated under sort/filter streams | R1 |
| 5 | Declarative dashboard | Strong | All 8 declarative documents + both runners (`avui-run`, `avui` CLI) covering run/validate/explain-layout/safe-mode/render-once and trust postures | One canonical per-app document + fixture recording + scenario-family declaration; `record`/`replay` are now terminal-free in both runtimes (headless capture) but not yet exercised by any example | R1 |
| 6 | Hybrid application | Partial | `declarative_host.cpp` (embedded host, static provider); `runtime_event_channels.py` (declarative host + code-side channels, providers inactive) | Code-registered widgets/providers composed into a declarative shell; controlled plugin discovery; both languages in one app shape | R2 |
| 7 | Custom widget/plugin | Partial | `tag_queries.py` (custom Widget subclass, property, derived tag); `widget_worker_dashboard.py` (widget-worker contract, qualified names, lane-2) | Full widget contract example (registry metadata, schema participation, DI scopes, persistence, headless golden) in both languages | R2 |
| 8 | Headless test suite | Partial | `headless_backend.py`/`.cpp` (single transactional frame); CLI `--render-once`; `avui record`/`replay` commands exist and run terminal-free (headless capture) | Golden display-list comparison, record/replay as an application-testing *tool* example; C++ and Python parity-shaped suite | R2 |
| 9 | Agent chat harness | Absent | Widgets exist in both runtimes (`avui/widgets/agent_transcript.py`, `agent_composer.py`; C++ `agent_transcript.hpp`, `agent_composer.hpp`) — unexercised by examples | Both language programs: streamed transcript, composer, cancellation chord, session persistence (staged-1.0) | R3 |
| 10 | Interactive REPL | Absent (surface-level partial) | `operations_palette.py` (Python palette, typed invocation, approvals); `choice_surfaces`/`operations_palette` widgets in both runtimes | REPL loop/profile composition, adapters; C++ program; staged-profile declaration | R3 |
| 11 | Approval flow | Partial | `operations_palette.py` (ApprovalRegistry, scoped allow, audit correlation, redaction, withdraw-on-shutdown semantics visible through the policy) | Dedicated example for the approval *overlay* lifecycle (`agent_approval` widget unexercised), grants, timeout/revoke, AC-12 fixture shape; C++ program | R3 |
| 12 | Tool inspector | Absent | Widgets exist in both runtimes (`agent_tool_inspector.py` / `.hpp`) — unexercised | Both language programs: tool detail, semantic tree, diagnostics drill-down | R3 |
| 13 | Diff review | Partial | `agent_diff_review.py` (model, inline/side projections, spans, inspection) | C++ program; keyboard-complete review actions; side-by-side *layout* (current example prints projections, does not arrange a live view) | R3 |

Bottom line for AVUI-DOC-012 (both-language executable set): today only the
Declarative-dashboard slice has genuine two-runner coverage; every code-level
reference application is Python-only, single-frame, or absent. AVUI-DOC-013
(scenario-family naming + citation) is satisfied by **no** example yet — no
example declares its scenario families in-tree; this inventory is the first
mapping artifact, and R1–R3 apps plus S-task citations must complete it.

## 6. Reuse guidance for R1–R3

Rules distilled from the batch card and Table 16.14 acceptance rows:

1. **Do not clone trivial tables.** A dashboard that is one provider feeding
   one Table is exactly what the reference apps must not be. Reuse threshold:
   the existing unit must already demonstrate ≥2 capability families
   (data + layout + interaction/render) before it is worth extending.
2. **R1 System dashboard**: start from `system_dashboard.py` for the Python
   program (already five native providers, composed layout, transactional
   frame) and from `process_monitor.yaml` for the declarative companion; write
   the C++ program fresh against `avui_core` public headers. Add freshness
   presentation (stale/degraded/error states per AC-04) — no current example
   shows it.
3. **R1 Log viewer**: `live_stream.yaml` is the seed (streams, bounded
   buffers, follow). The regex budget, virtualization, and export surfaces
   have no example precedent — they are new work, not reuse.
4. **R1 Process viewer**: reuse `process_monitor.yaml`'s keyed Table and
   `provider_table_app.py`'s binding shape; add interactive sort/filter and
   probe cancellation (new).
5. **R1 Declarative dashboard**: consolidate — pick one dashboard (or
   `hello.yaml` + one dashboard) as the canonical document, add a recording
   fixture and the zero-code CLI path proofs; do not fork six new documents.
6. **R2**: `declarative_host.cpp`/`runtime_event_channels.py` are the hybrid
   seeds; `tag_queries.py` and `widget_worker_dashboard.py` are the custom-
   widget seeds; `headless_backend.{py,cpp}` are the headless-suite seeds.
   None of these is a finished app — each lacks forms/dialogs, plugin
   discovery, registry/schema/DI/persistence, or golden/record-replay usage
   respectively.
7. **R3**: `operations_palette.py` (REPL/approval surfaces) and
   `agent_diff_review.py`/`agent_task_graph.py` (diff/graph) are the only
   agent-surface examples. Transcript/composer/tool-inspector/approval-overlay
   widgets exist in both runtimes but have zero example coverage — R3 builds
   both-language programs from them with deterministic fake agents.
8. **Index consolidation belongs to I07** (single writer for
   `examples/README.md`); R tasks must not edit the shared index.

## 7. What is *not* a reference application (anti-overstatement)

- A six-command declarative dashboard is a strong Declarative-dashboard
  exhibit but is not the Admin console, the Hybrid application, or a
  code-level app: it has no forms, dialogs, code-registered components,
  plugins, or focus-scope interaction beyond quit.
- `provider_table_app.py` is a chapter-12 worked example (one provider → one
  inferred Table): it is explicitly the kind of single-surface program the
  reference-app acceptance rules reject as a complete app.
- `agent_diff_review.py` prints model projections; it does not mount a live
  side-by-side view or accept keyboard review actions.
- `headless_backend.{py,cpp}` are single-frame API demonstrations, not a test
  *suite* application.
- `hello.yaml` is a starter, not a dashboard; its value for R1 is the
  zero-trust core-profile run path.

## 8. Public-installed-API and index audit

### 8.1 Verified API hygiene

- **Python**: all 28 scripts import only the top-level public `avui` package
  (modules `avui`, `avui.backend`, `avui.commands`, `avui.config`,
  `avui.control`, `avui.core`, `avui.data`, `avui.doctor`, `avui.events`,
  `avui.focus`, `avui.layout`, `avui.messages`, `avui.observability`,
  `avui.plugins`, `avui.render`, `avui.runtime`, `avui.style`,
  `avui.tags`, `avui.testing`, `avui.text`, `avui.widget`,
  `avui.widgets`) plus the example-local `avui_worker_example` sibling
  package (resolved via the script directory on `sys.path`; ships inside
  `examples/python/`, not inside the library). No script manipulates
  `sys.path`, reads `python/avui/**` internals, imports test helpers, or uses
  another checkout's environment. Two caveats, both minor and for the example
  owners/D4 rather than this task:
  - `system_dashboard.py` imports `avui.data.models.KeyedListModel` and
    `provider_table_app.py` imports `avui.data.providers.CallableProvider`
    via submodules although both names are curated exports of `avui.data`;
    the parent-package form is the curated public path.
  - `tag_queries.py` imports `JsonValue` from `avui.widget.property`; the
    curated public spellings are `avui.JsonValue` and `avui.data.JsonValue`.
    The submodule form ships in the wheel but bypasses the curated surface
    that `python/avui/api_surface.json` and AVUI-DOC-015 check.
- **C++**: both programs include only installed public headers
  (`avui/backend/headless.hpp`, `avui/config/{runtime_host,source,validation}.hpp`,
  `avui/runtime/scheduler.hpp`), all covered by
  `install(DIRECTORY include/avui …)` in `cpp/CMakeLists.txt`, and link only
  the public `avui_core`/`avui_config` targets. No source-tree private
  includes. The installed-package consumer test corroborates header
  usability outside the build tree.
- **Declarative documents**: only `avui.app/v1` schema surfaces; the whole
  gallery passes generated-schema validation (`test_declarative_gallery_passes_full_validation`
  and `avui validate --trust trusted` re-run natively for all six dashboards).

### 8.2 Defects and index drift found (integration deltas — not edited here)

1. **`examples/README.md` native commands are stale.** Every native invocation
   in that file passes the config as the first argument
   (`build/cpp/avui-run examples/hello.yaml`, `… --trust trusted`,
   `… --explain-layout --format json`, `… --safe-mode`). The shipped stable
   CLI dispatcher (since AVUI-CLI-001…, commit `51541bc3`) requires the
   subcommand form: `avui-run run examples/hello.yaml [--render-once|--trust
   trusted|--safe-mode]` and `avui-run explain-layout <config> --format json`.
   The bare form exits 2 with `avui: unknown command 'examples/hello.yaml'`
   (verified). The Python-CLI lines in the README are correct. Owner: D1/I07
   during index consolidation.
2. **`examples/python/runtime_event_channels.py` is missing from
   `examples/README.md`** — neither the API table nor the run list mentions
   it, although `test_examples.py` executes it and the AVUI-CLI-015 matrix
   row cites it. Owner: I07 (index), evidence exists here.
3. **`docs/progress_matrix.md` AVUI-CLI-015 row undercounts the gallery**:
   "Eleven Python and two C++ consumer examples" — the tree now holds 15
   Python scripts (14 README-indexed) plus the `avui_worker_example` package
   and 2 C++ programs. Owner: integrator when updating the matrix (T1/I07).
   **Resolved in two steps:** Wave F consolidated the README index, and the
   Wave H defect pass updated the matrix row — it now counts twenty-eight
   Python and twelve C++ consumer examples, matching §1 of this inventory.
4. **`avui record` cannot run without a TTY** (this audit: exit 2 with a
   structured `BackendError — initialize: input and output must both be
   terminals` and a written crash report; a recording header file was still
   produced). Expected environment-bound behavior; the R1 declarative fixture
   and R2 headless-suite examples should plan for a PTY harness (as S1/S4
   scenarios do) or library-level record/replay, and the D1 guide must not
   present `record` as runnable from a pipe.
   **Resolved (Wave H):** `record`, `run --record`, and `run --replay` now
   complete with no TTY in both CLIs — headless capture per ADR-0003 §6
   (VirtualClock + HeadlessBackend in-memory run, restricted trust, frame
   observer, settle loop), with overwrite without `--force` under no TTY
   exiting 2 on the structured `pass --force` diagnostic instead of writing
   partial artifacts; interactive scrub remains the only terminal-acquiring
   path.
5. **Environment note, not a defect**: on this host the worktree files are
   group-writable (mount option), so `avui validate --trust trusted` emits an
   `AVC-SECURITY-FILE-PERMISSION` warning for every gallery file. The warning
   is correct behavior; verification of `ok: true` was not affected.

## 9. Verification evidence (this audit, this machine)

Python (pip venv `/av/venvs/avui-b07-r0`, Python 3.12.13, `avui` installed
editable from this worktree with `[dev]` extras):

```sh
/av/venvs/avui-b07-r0/bin/pytest python/tests/test_examples.py python/tests/test_spec_examples.py -q
# 6 passed  (runs all 15 Python examples as clean-subprocess consumers,
#            validates the declarative gallery against the generated schema,
#            and enforces gallery composition guarantees)

/av/venvs/avui-b07-r0/bin/avui run examples/hello.yaml --render-once        # exit 0, frame printed
/av/venvs/avui-b07-r0/bin/avui validate examples/declarative/process_monitor.yaml \
    --trust trusted --format json                                            # ok: true
/av/venvs/avui-b07-r0/bin/avui explain-layout examples/declarative/git_activity.yaml \
    --format json                                                            # valid JSON report
/av/venvs/avui-b07-r0/bin/avui run examples/declarative/process_monitor.yaml --safe-mode
                                                                            # exit 0, inert summary, terminal not acquired
/av/venvs/avui-b07-r0/bin/avui record examples/hello.yaml /tmp/r0-rec.avui-recording --force
                                                                            # exit 2: BackendError "input and output
                                                                            # must both be terminals" (TTY-bound, see 8.2.4)
```

C++ (host quirk honored: `/usr/bin/cmake` with `LD_LIBRARY_PATH` unset,
because the session's bundled `LD_LIBRARY_PATH` breaks CMake's module lookup;
build dir `build-r0` inside this worktree):

```sh
env -u LD_LIBRARY_PATH /usr/bin/cmake -S . -B build-r0 -DCMAKE_BUILD_TYPE=Debug -DAVUI_BUILD_TESTS=OFF
env -u LD_LIBRARY_PATH /usr/bin/cmake --build build-r0 \
    --target avui-example-headless avui-example-declarative-host avui_cli -j"$(nproc)"
# success

./build-r0/cpp/avui-example-headless          # exit 0, frame + commits=1 runs=3
./build-r0/cpp/avui-example-declarative-host  # exit 0, framed embedded-app render
build-r0/cpp/avui-run run examples/hello.yaml --render-once   # exit 0, frame
build-r0/cpp/avui-run validate examples/declarative/process_monitor.yaml \
    --trust trusted --format json              # exit 0, ok report, trust: trusted
build-r0/cpp/avui-run run examples/declarative/disk_usage.yaml --safe-mode
                                               # exit 0, trust=inspect-only inert summary
for n in process_monitor disk_usage git_activity environment_browser user_accounts live_stream; do
  build-r0/cpp/avui-run explain-layout "examples/declarative/$n.yaml" --format json
done                                          # all six: exit 0, valid JSON (mirrors CTest
                                              # example_declarative_* registration)
```

## 10. Known limitations of this inventory

- Interactive live runs of the seven dashboards (real `ps`/`df`/`git` output)
  were not driven to completion in a PTY during this audit; their headless
  paths (validate/explain-layout/safe-mode/render-once) were, in both
  runners, and the Python example suite exercises the full gallery
  validation programmatically.
- Requirement-ID mapping is deliberately family-level except where the
  progress matrix already cites an example by name; exact per-ID accounting
  is T1's regenerated ledger, not this report.
- The C++ side was verified with example/CLI targets only (no full native
  suite re-run); the swarm baseline recorded the complete native suite green
  at the batch base and CTest registration for all example tests is
  unchanged by this task (this task adds documentation only).
