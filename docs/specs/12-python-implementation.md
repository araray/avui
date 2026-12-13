## 13. Python 3.11+ Implementation Specification

**Document control:** version `1.0.0-draft.1`; status: draft; master file `12-python-implementation.md` of the 17-file Markdown master set; depends on files 00 (governance, ID grammar, verification registry), 02 (canonical names, `avui://` address grammar), 03 (runtime queue/scope/task model, single-writer invariant, lifecycle machines), 04 (backend interface contract, capability profile, cell model), 05 (widget catalog), 06 (providers, parsers, models, bindings), 07 (declarative schema, profiles, CLI), 08 (tags and selectors), 09 (agent/REPL profile), 10 (MCP/AHP gating semantics), 11 (C ABI error object mirrored by the Python exception hierarchy, cross-language parity suite), and 13 (persistence, plugins, and inspector/tooling surfaces cited by Table 13.1 and Table 13.9); feeds file 14 (quality/CI matrix realization), file 15 (Python acceptance criteria and parity evidence), and file 16 (republished Python API sketch appendix).

- **Last change:** 2026-09-02 — integration revision pass 3 (system-provider applicability reconciliation; no requirement changed).
- **Change summary:** specified the package/module layout with enforced dependency rules and the curated typed public surface (Table 13.1); the Python 3.11+ floor and the pure-Python install guarantee; the asyncio-native concurrency realization of the file 03 model with bounded thread/process executors and the safe sync wrapper, including the asyncio and sync worked example; the backend shipping order (curses and headless first, direct VT and Windows staged) with the no-curses-leakage rule; the provider/CLI realization of files 06 and 07 with identical shared-JSON-Schema validation; clarified that POSIX process providers use native asyncio subprocess transports while Windows awaits the assign-before-resume Job Object supervisor through the provider-scoped bounded thread facility; the extras/plugin gating matrix (Table 13.9); the dependency and packaging-metadata policy; and the parity-suite, CI-matrix, and test-infrastructure obligations.
- **Affected canonical requirement IDs:** AVUI-PY-002…030.
- **Reviewer / approver:** writing swarm / orchestrator per [file 00, §1.3.2].

This chapter is the Python realization contract for the language-neutral specification [SRC-C C-01, D-01]. It assigns Python-specific obligations — module layout, typing, asyncio integration, backend shipping order, packaging, extras, and test infrastructure — and points back to files 02–10 for every norm it does not own. Nothing here relaxes or restates a language-neutral rule: the runtime model is owned by [file 03, §4.2, §4.4], the backend contract by [file 04, §5.1], the provider and binding semantics by [file 06], the declarative schema and CLI by [file 07], and the MCP/AHP feature-layer semantics by [file 10]; this chapter binds those contracts to CPython 3.11+ mechanisms only. Where the two realizations must agree bit-for-bit (schemas, golden display lists, diagnostics), the shared artifacts of [file 02, §3.1] and the parity suite of §13.4.2 are the arbiter, not prose [SRC-C D-34]. This chapter continues the `AVUI-PY-*` sequence after AVUI-PY-001, allocated by [file 01, §2.4.2] (Table 2.9), and allocates no `AVUI-API-*` IDs: the public-API classification obligations of §13.1.1 are Python-surface-specific and are recorded in the `PY` area.

### 13.1 Package Layout and Typing

#### 13.1.1 Package and module layout with a curated, fully typed public surface

The AVUI/Python distribution ships one importable top-level package, `avui`, whose internal structure reinforces the architecture's dependency direction: leaf value modules at the bottom, the object model and rendering core in the middle, backends, providers, widgets, configuration, and tooling above, and optional integrations outside the mandatory runtime [SRC-A §37.1; SRC-B §2.5]. Table 13.1 fixes the layout obligations; individual filenames inside a listed module may change between minor releases, but the package boundaries, the dependency rules, and the curated public surface may not.

**Table 13.1 — Package/module layout, dependency rules, and surface classification**

| Package / module | Contents (representative) | Dependency rule (enforced by architecture tests) | Public surface |
|---|---|---|---|
| `avui` (`__init__.py`, `app.py`, `errors.py`, `typing.py`) | Curated re-exports: `Application`, `View`, `Widget`, `Container`, `reactive`, `command`; `__version__`; structured exception hierarchy; shared public protocols | Re-exports only; no logic; no terminal or backend imports | Stable |
| `avui.core` | Lifecycle machines, asyncio runtime coordinator, runtime queue, scheduler/timers, command registry and context, normalized events, reactive properties, optional store, typed registries, service scopes, structured diagnostics | Depends on `avui.geometry`, `avui.text`, stdlib only; never on backends, widgets, or config | Stable subset; internals underscore-private |
| `avui.geometry`, `avui.text` | `Point`/`Size`/`Rect`/`Constraints`/`Region`; grapheme segmentation, display width, wrapping, sanitization | Leaf modules: depend on no other `avui` module | Stable |
| `avui.dom` | Widget/Container/View/Overlay base types, tree ownership, identity/query, semantics | Depends on core abstractions, geometry, style interfaces; never on concrete backends | Stable base types; internal nodes internal |
| `avui.focus` | Focus manager, scopes, traversal, hit testing | Depends on `avui.dom` and core events only | Stable |
| `avui.style` | Typed style values, semantic tokens, themes, selectors, resolver | Depends on geometry/text values; no render or backend imports | Stable |
| `avui.layout` | Stack/dock/overlay/scroll (`core-1.0`); flex/grid (`staged-1.0` per [file 04, §5.4]) | Depends on dom/geometry/style interfaces only | Stable |
| `avui.render` | Cell model, canvas, painter, display list, compositor, damage, diff | Depends on geometry, text, style values; never on concrete widget types | Provisional (painter); display-list serialization stable |
| `avui.backend` | Backend ABC, capability profile, input normalization, `curses_backend`, `headless`, `vt` (staged), `windows` (staged) | May depend on render output types; never on widgets; only `curses_backend.py` imports `curses` | Stable ABC and `HeadlessBackend`; concrete constructors provisional |
| `avui.data` (+ `avui.data.providers`) | Provider ABC, provider manager, sample envelope, bindings, transforms, models; static/callable/timer/channel/file/process providers per [file 06, §7.2] | Depends on core/data interfaces; process provider uses `asyncio` subprocess APIs; no widget imports | Stable |
| `avui.widgets` | The file 05 catalog: label/text, button, input, progress, list, table, tree, forms, dialog, menu, status | Depends on public dom/layout/render/data interfaces only; never imports `curses` or a concrete backend | Stable per widget staging of [RAT §2] |
| `avui.config` | Schema models, YAML/JSON parsers, loader, builder, references, includes, migrations, normalization per [file 07] | Knows the public registries; must not import every concrete extension (AVUI-PY-002); built-ins register via §13.1.1 bootstrap | Stable loader entry points; schema internals internal |
| `avui.persistence` | Snapshot/storage/migrations per [file 13] | Depends on core services and config schema types only | Provisional |
| `avui.plugins` | Plugin metadata, discovery, policy per [file 13] | Depends on core registries; never imports discovered plugins at package import time | Provisional |
| `avui.testing` | `HeadlessBackend` harness, fake clock, event injection, provider doubles, golden display-list assertions | May use public API plus designated test-support internals; no production module may depend on it | Stable test-support API |
| `avui.tools` | Inspector, `doctor` report assembly, debug overlays per [file 13] | Depends on public introspection APIs | Provisional |
| `avui.cli` | `avui` entry point and the stable-1.0 subcommands of [file 07, §8.6] | Depends on public API and config loader only | Stable (command-line contract) |

The dependency rules of Table 13.1 are executable, not aspirational: the repository carries architecture tests that import each package boundary and fail on a forbidden edge — `avui.widgets` importing `curses`, `avui.config` importing a concrete optional provider, any production module importing `avui.testing`, or any optional extra becoming a transitive import of core startup (AVUI-PY-002) [SRC-A §37.2]. The curated top-level surface shields users from this internal layout: `from avui import Application` and the subpackage imports of [SRC-A §25.2] (`avui.widgets`, `avui.layout`, `avui.data`, `avui.style`, `avui.testing`) are the supported spellings, and internal modules may be reorganized without breaking them (AVUI-PY-003).

Every name on the curated surface carries a classification — **stable**, **provisional**, or **internal** — recorded in a generated API-surface manifest [retained item 138]. Stable names follow semantic versioning: breaking changes require a major version; deprecations are targeted (they name the replacement and the removal release) and emit standard `DeprecationWarning` categories plus structured diagnostics. Provisional names may change in minor releases with explicit changelog notice. Internal names (leading underscore, or modules absent from the manifest) carry no compatibility promise, and the manifest diff is a CI gate so an accidental export is a build failure, not a surprise (AVUI-PY-005).

The public API is fully typed: every public function, method, property, and reactive attribute carries complete annotations, the distribution ships a PEP 561 `py.typed` marker, and strict-mode checking (both a mypy-strict and a pyright-strict pass) over the public surface is clean in CI (AVUI-PY-004). Construction conventions follow [SRC-A §25.3]: `id=` is keyword-only and optional (generated IDs are not persistence-stable per [file 13]); children may be positional in container constructors; style and layout properties accept typed objects and concise typed literals; invalid constructor arguments fail before mount; and public mutable collections are observable wrappers or are mutated through invalidation-preserving methods. Lookup follows `app.get()` (optional) versus `app.require()` (raising `WidgetNotFoundError` naming expected and actual types) semantics.

Bootstrap is explicit and side-effect-free. Importing `avui` or any submodule neither initializes a terminal, opens a descriptor, mutates global registries beyond safe metadata collection, nor configures logging; built-in registration (widgets, providers, transforms, themes) runs through an explicit bootstrap invoked by `Application` or CLI construction, and that bootstrap is idempotent and test-isolatable — two applications in one process, or one test suite, can each build a pristine registry (AVUI-PY-006) [SRC-A §37.4, §25.5]. Command decorators collect metadata only; they never start the runtime at import time.

Failure reporting uses a structured exception hierarchy rooted at `AvuiError` — `ConfigurationError`, `ValidationError`, `LifecycleError`, `WidgetError`, `WidgetNotFoundError`, `DuplicateIdError`, `LayoutError`, `RenderError`, `BackendError`, `ProviderError`, `BindingError`, `CommandError`, `PersistenceError`, `PluginError`, `CapabilityError` [SRC-A §25.6]. Every structured exception carries, beyond its message, a stable machine-readable code, a category, a retry-safety flag, structured context (including the `avui://` address or config source location where one exists, per [file 02, §3.5] and [file 07, §8.5]), and a remediation hint; these fields mirror the structured error object of the C ABI ([file 11]) so parity tests can compare them (AVUI-PY-007). Standard streams are disciplined: library code never calls `logging.basicConfig()` (named loggers and structured diagnostic events only, sinks owned by the host or the standalone runner); while terminal mode is active, stray writes to `sys.stdout`/`sys.stderr` are captured and routed to diagnostics, and a strict-stdio development mode turns any such write into a test-failing error (AVUI-PY-008) [SRC-B OBS-001; SRC-A §25.7].

**Table 13.2 — Normative requirements: layout, typing, and public API conventions**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-002 | The distribution MUST ship the package layout of Table 13.1 with its dependency rules enforced by architecture tests: `geometry`/`text` depend on no other `avui` module; `render` does not depend on concrete widget types; `dom` does not depend on concrete backends; `widgets` never imports `curses`; `config` does not import every concrete extension; no production module depends on `avui.testing`; no optional extra is a transitive import of core startup. | Build-target inspection; Unit or property test (architecture/dependency tests) | core-1.0 | [SRC-C C-01]; [SRC-A §37.2]; retained item 138 |
| AVUI-PY-003 | The package MUST expose a curated public import surface (top-level `avui` re-exports plus `avui.widgets`, `avui.layout`, `avui.data`, `avui.style`, `avui.testing`) that shields users from internal module layout, and internal modules MUST be reorganizable without breaking that surface. | API surface inspection | core-1.0 | [SRC-A §25.2]; D01:API-002 |
| AVUI-PY-004 | The public API MUST be fully type-annotated, the distribution MUST ship a PEP 561 `py.typed` marker, and strict static type-checking of the public surface MUST pass in CI. | API surface inspection; CI matrix entry | core-1.0 | [SRC-C N-06, D-21]; [SRC-A §25.1] |
| AVUI-PY-005 | Every curated public name MUST carry a stable/provisional/internal classification in a generated API-surface manifest; stable names MUST follow semantic versioning with targeted deprecations naming replacement and removal release, and manifest diffs MUST be CI-gated. | API surface inspection | core-1.0 | retained item 138; [SRC-A §24.10] |
| AVUI-PY-006 | Importing `avui` or any submodule MUST NOT initialize a terminal, open descriptors, mutate global registries beyond safe metadata collection, or configure logging; built-in registration MUST run through an explicit bootstrap invoked by `Application` or CLI construction that is idempotent and test-isolatable. | Unit or property test (import-isolation and double-bootstrap tests) | core-1.0 | [SRC-A §37.4, §25.5]; retained item 138 |
| AVUI-PY-007 | Public failures MUST be raised as the structured exception hierarchy of §13.1.1, each carrying a stable machine-readable code, category, retry-safety flag, structured context (address or source location where applicable), and remediation hint, mirroring the C ABI error object fields of [file 11]. | Unit or property test; API surface inspection | core-1.0 | [SRC-A §25.6]; [SRC-C C-01] |
| AVUI-PY-008 | Library code MUST NOT call `logging.basicConfig()`; while terminal mode is active, stray writes to `sys.stdout`/`sys.stderr` MUST be captured into diagnostics, and a strict-stdio development mode MUST turn any such write into an error. | Unit or property test; Acceptance scenario run | core-1.0 | DS:OBS-001; [SRC-A §25.7] |

#### 13.1.2 Python 3.11+ floor and the pure-Python install guarantee

The minimum supported interpreter is Python 3.11, and only 3.11+ syntax, stdlib modules, and semantics may appear in shipped code [SRC-C D-21]. The floor buys three load-bearing stdlib capabilities used elsewhere in this chapter: `asyncio.TaskGroup` for scoped-task realization (§13.2.1), exception groups for fan-in of scoped failures, and modern typing (`Self`, `TypeVarTuple`, `tomllib` for packaging metadata tests). The published support window is the set of CPython versions under upstream security support at release time, recorded per release in the capability profile; packaging metadata declares `requires-python = ">=3.11"` so resolution fails before install on older interpreters (AVUI-PY-009). AVUI-PY-001 ([file 01, §2.4.2], Table 2.9) fixes the same floor as a product-level requirement; this section owns its packaging realization.

The C++ core is an optimization, never a prerequisite. A deployment may elect to run AVUI/Python on top of the AVUI/C++ core through the bindings of [file 11, §12.3] — for example to share one rendering core across a mixed-language fleet — but a pure-Python install must work end to end with no C++ artifacts: the reference backends of §13.3.1, the full provider set of §13.3.2, the declarative loader, and the CLI all run on the stdlib plus the declared pure-Python dependencies of §13.4.1 (AVUI-PY-010). The parity suite of §13.4.2 is what makes this guarantee meaningful: the pure-Python build passes the same conformance corpus the C++ build passes, so "pure Python" is a supported configuration, not a degraded one [SRC-C N-06, C-01].

**Table 13.3 — Normative requirements: interpreter floor and install guarantee**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-009 | The distribution MUST require Python 3.11 or later (declared as `requires-python = ">=3.11"`), MUST NOT use pre-3.11 compatibility shims, and MUST publish its supported-version window per release in the capability profile. | Packaging/install test in CI; Specification review | core-1.0 | [SRC-C D-21]; [SRC-A §32.3] |
| AVUI-PY-010 | A pure-Python install MUST provide the complete functionality of this chapter — backends, providers, loader, CLI — with no C++ core artifacts; use of the C++ core through [file 11] bindings MAY be offered but MUST NOT be required, and MUST NOT change observable conformance-suite outcomes. | Packaging/install test in CI (minimal environment); Conformance parity suite | core-1.0 | [SRC-C N-06, D-21, C-01] |

### 13.2 Concurrency Realization

#### 13.2.1 The asyncio-native canonical runtime with bounded executors

The language-neutral concurrency rule — one UI writer, one explicit runtime queue, scoped tasks and workers — is owned by [file 03, §4.2.2] and is not re-specified here; this section binds it to asyncio [SRC-C D-09, C-03]. In AVUI/Python the UI-writer context *is* the event loop thread: the central runtime queue of [file 03, §4.4.1] is implemented as an asyncio-aware ordered queue with the same priority lanes and coalescing rules, drained on the loop; scoped tasks of [file 03, §4.4.2] are realized as `asyncio.Task` objects grouped in an `asyncio.TaskGroup` per scope (application, view, provider, command), so scope teardown is TaskGroup cancellation with the scope/cancellation matrix and bounded grace of [file 03, §4.4.3]; timers are `loop.call_later` handles owned by their scope; and the single-writer invariant (C1 of [file 03, §4.2.2]) is realized as loop-thread identity, asserted by a dev/test-mode check that raises on any backend-output or mounted-state mutation from a foreign thread (AVUI-PY-011). Invariant C3 — no blocking call on the UI-writer context — is enforced by the executor rule below plus a dev-mode blocking-call watchdog; C4 and C5 hold unchanged (the runtime holds no lock across user callbacks; POSIX signal handlers only set a flag or write a self-pipe byte whose fd is registered with `loop.add_reader`, and on Windows console input events and polling replace signals per [file 04, §5.1.5]).

Blocking work moves to bounded thread executors; CPU-heavy work moves to bounded process executors (AVUI-PY-012, AVUI-PY-013) [SRC-A §21.4, §21.5]. The public surface is two scoped facilities:

```python
result = await app.workers.run_blocking(read_large_log, path)   # bounded thread executor
result = await app.workers.run_cpu(parse_large_snapshot, data)  # bounded process executor
```

Both are owned by the calling scope: cancelling the scope cancels or abandons the underlying future according to the executor's stated policy, and both report through the runtime diagnostics of [file 03, §4.5]. Defaults and bounds are documented knobs, not hidden constants (Table 13.4); a process executor additionally carries the serialization constraint that arguments and results must be picklable, payloads are size-bounded, and worker processes are spawned with spawn-equivalent semantics and never inherit terminal handles, matching the supervision rules of [file 03, §4.2.5].

**Table 13.4 — Executor defaults and bounds (all overridable at `Application` construction)**

| Knob | Default | Bound rule |
|---|---|---|
| Thread executor workers | `min(32, (os.cpu_count() or 1) + 4)` | Hard ceiling configurable; never unbounded |
| Thread executor pending-work queue | 1024 submissions | Overflow applies the caller-selected backpressure policy of [file 06, §7.5] (block-the-submitter is forbidden on the UI context; default is fail-fast with a structured `ProviderError`/`CommandError`) |
| Process executor workers | `os.cpu_count() or 1` | One process per CPU maximum by default |
| Process executor payload | 16 MiB per call | Larger payloads require explicit streaming through a [file 06] stream provider |
| Abandon-on-cancel grace | 2 s | After grace, the worker is abandoned (thread) or terminated (process) per [file 03, §4.2.5] |

Libraries that invoke callbacks from foreign threads (native libraries, blocking SDKs, `soundcard`-style pollers) are served by explicit adapters: a thread-safe `post_to_ui` built on `loop.call_soon_threadsafe`, and a `call_in_loop` bridge returning an `asyncio.Future` awaitable in the loop. Foreign-thread callbacks must never mutate widget or model state directly (C2 of [file 03, §4.2.2]) and must not retain references to disposed widgets; the adapter API takes weak references where a widget target is implied, and the dev-mode assertion of AVUI-PY-011 turns violations into immediate failures rather than heisenbugs (AVUI-PY-014).

**Table 13.5 — Normative requirements: asyncio runtime and executors**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-011 | The canonical Python runtime MUST be asyncio-native: the [file 03, §4.4.1] runtime queue MUST be drained on the event loop of the UI-writer thread, scoped tasks MUST be realized as `asyncio.Task`s grouped in per-scope `asyncio.TaskGroup`s honoring the [file 03, §4.4.3] cancellation matrix, and the single-writer invariant MUST be enforced as loop-thread identity asserted in development and test modes. | Unit or property test (scope-teardown and cross-thread assertion); Conformance parity suite | core-1.0 | [SRC-C D-09, C-03, N-06] |
| AVUI-PY-012 | Blocking work MUST NOT execute on the UI-writer loop; the runtime MUST provide a scoped, bounded thread-executor facility (`run_blocking`) with configurable worker ceiling and bounded pending queue whose overflow policy is explicit and never silently unbounded. | Unit or property test; Complexity or resource-bound analysis | core-1.0 | [SRC-C D-09]; [SRC-A §21.4] |
| AVUI-PY-013 | CPU-heavy work MUST be routable to a scoped, bounded process-executor facility (`run_cpu`) whose arguments and results MUST be picklable, whose payloads MUST be size-bounded, and whose workers MUST be created with spawn-equivalent semantics and MUST NOT inherit terminal handles. | Unit or property test; Complexity or resource-bound analysis | core-1.0 | [SRC-C D-09, C-03]; [SRC-A §21.5] |
| AVUI-PY-014 | The runtime MUST provide thread-safe adapters (`post_to_ui`, `call_in_loop`) for foreign-thread callbacks; foreign threads MUST NOT mutate widget or model state directly, adapters MUST NOT retain strong references to disposed widgets, and violations MUST fail fast in development and test modes. | Unit or property test (foreign-thread injection) | core-1.0 | [SRC-A §21.4]; [SRC-C C-03] |

#### 13.2.2 The safe synchronous wrapper

Embedding hosts — scripts, REPLs, test runners, Jupyter-style kernels — frequently cannot write `async def main`. AVUI/Python therefore ships a synchronous convenience wrapper, `Application.run() -> int`, that constructs and drives a private event loop and returns the application exit code. The wrapper is deliberately fragile in exactly one direction: it is valid only when no event loop is running in the calling thread. If a loop is running, `run()` raises a structured `LifecycleError` (code `AVUI-E-LOOP-ACTIVE`) whose remediation field names the correct spelling — `await app.run_until_stopped()` inside the host loop — instead of nesting a loop, patching the host loop, or silently replacing it (AVUI-PY-015) [SRC-C D-09, N-06; SRC-A §11.6]. Loop-nesting libraries (of the `nest_asyncio` class) are never applied by the framework. The wrapper and the native form are observationally equivalent: identical queue semantics, identical lifecycle transitions, identical rendered frames.

**Worked example: asyncio and sync forms of one provider-to-table application.** The example wires a callable provider to a `Table` through a binding, in both supported spellings. The shared construction:

```python
from avui import Application
from avui.layout import Vertical
from avui.widgets import Label, Table
from avui.data.providers import CallableProvider


def build_app() -> Application:
    app = Application(id="metrics", title="Metrics")
    table = Table(id="cpu-table")
    app.set_root(Vertical(Label("CPU per core"), table))

    async def sample_cores() -> list[dict[str, object]]:
        ...  # blocking-free sampling; returns one record per core
        return [{"core": 0, "percent": 12.5}, {"core": 1, "percent": 3.0}]

    app.providers.add("cpu", CallableProvider(sample_cores, interval=1.0, stale_after=3.0))
    app.bind(source="provider:cpu.records", target="widget:cpu-table.rows")
    return app
```

The `app.bind(source=…, target=…)` call declares a binding that resolves against the binding declaration schema — Schema 7.2 of [file 06, §7.6.2] — with schema defaults (direction, null policy, update mode, queue depth) filling the unspecified fields; an unresolvable source path or an incompatible target type fails validation with source-path diagnostics before terminal mode, per AVUI-DAT-032.

*Inputs and expected state transitions (both forms).* On startup the provider manager issues `start`, moving the provider `CREATED → STARTING → READY` per the FSM of [file 06, §7.1.2]; the first sample is delivered as a runtime-queue message on the loop, the binding engine applies `provider:cpu.records → widget:cpu-table.rows`, and the table's model update invalidates paint before the next frame — never from the provider's own context. If sampling stops for more than `stale_after` (3.0 s), the provider transitions `READY → STALE` and the table shows last-good rows with the stale presentation of [file 06, §7.6.5]. Under the headless backend, the committed frame after the first sample contains the two records above as rows, and the golden display list is byte-identical between the two forms below.

*Asyncio form (canonical):*

```python
import asyncio

async def main() -> int:
    app = build_app()
    async with app:                      # startup ordering of [file 03, §4.3.3]
        return await app.run_until_stopped()

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
```

*Sync wrapper form (valid only with no running loop):*

```python
def main() -> int:
    return build_app().run()             # private loop created and driven internally

if __name__ == "__main__":
    raise SystemExit(main())
```

*Failure form:* calling `build_app().run()` from inside a coroutine — or any context where `asyncio.get_running_loop()` succeeds — raises `LifecycleError` with code `AVUI-E-LOOP-ACTIVE`, retry-safety `true` (the application object is unstarted and reusable via `await app.run_until_stopped()`), and remediation text naming the async spelling. The same guarantee applies to the declarative path: `avui run app.yaml` ([file 07, §8.6]) uses the wrapper internally and fails identically if embedded in a host loop.

**Table 13.6 — Normative requirement: synchronous wrapper**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-015 | `Application.run()` MUST be usable only when no event loop is running in the calling thread; with a running loop it MUST raise a structured `LifecycleError` carrying code, retry-safety, and remediation naming `await app.run_until_stopped()`, and MUST NOT nest, patch, or replace the host loop. The wrapper MUST be observationally equivalent to the asyncio-native form (identical queue semantics, lifecycle transitions, and rendered frames). | Unit or property test (running-loop detection, wrapper/native golden equivalence) | core-1.0 | [SRC-C D-09, N-06]; [SRC-A §11.6] |

#### 13.2.3 Application-owned theme updates

The code-constructed `Application.theme` exposes its current `CompiledTheme`. `Application.set_theme(theme)` selects the theme before startup or changes it on the active application loop. Startup uses the selected theme for its first frame. A live change replaces the style engine inputs, advances the theme epoch and wakes a full repaint. The root view, focus, provider state and widget models retain their identities.

Compile source themes with `avui.style.compile_theme`. A live caller from another thread must use `call_in_loop` or `post_to_ui`. A closing or closed application rejects the change. During a managed suspension, the next frame uses the selected palette when the backend is restored.

### 13.3 Backend and Provider Realization

#### 13.3.1 Backend shipping order and the no-curses-leakage rule

The backend interface contract, capability profile, support matrix, and Windows tiering are owned by [file 04, §5.1]; this section fixes only what AVUI/Python ships, in what order, and with what Python-specific mechanics [SRC-C C-07]. The shipping order is: **curses (POSIX) and headless first**, then the **direct ANSI/VT** backend, then the **Windows** backend (Console API with VT processing, ConPTY for hosted child sessions, job objects, console input events, and the polling fallback of [file 04, §5.1.5] — never a fake SIGWINCH). Curses and headless are `core-1.0`; direct VT and Windows are `staged-1.0`, and the capability profile of [file 04, §5.1.2] reports which backends a given build carries (AVUI-PY-016, AVUI-PY-017). Every shipped backend passes the same backend conformance suite against the same normalized behavior; backend-specific exceptions exist only as documented capability-profile differences [SRC-A §32.5].

The curses boundary is sealed. Exactly one module, `avui.backend.curses_backend`, imports `curses`; no `curses` object, constant, window, panel, or error type crosses the backend boundary into render, dom, widgets, config, or user code — the architecture tests of AVUI-PY-002 include an import-graph check and an API-surface check for this (AVUI-PY-018). Users can therefore write applications, and the entire conformance corpus can run, without `curses` importability (relevant on Windows, where the stdlib omits it). Inside the boundary, the backend implements the mechanics inherited from [SRC-A §12.4]: safe terminal-mode acquisition and restoration integrated with the [file 03, §4.1.4] exception-safe guarantee; nonblocking or timeout-based input integrated with the event loop; one physical curses window into which the composed canvas is rendered — never one subwindow per widget; batched commit via `noutrefresh`/`doupdate`; a bounded color-pair cache mapping resolved styles to pairs; resize handled through the safe-resize path of [file 04, §5.1.7]; and every curses failure translated into a typed `BackendError` with operation and capability context, never raw control sequences in user-facing logs (AVUI-PY-019).

The headless backend is a first-class production artifact, not a test stub: it implements the full normalized interface, and its committed frame is queryable as a cell matrix, as plain text with configurable trailing-space treatment, as styled runs, and as the canonical serialized display-list snapshot of [file 04, §5.2.3] — the artifact the golden tests of §13.4.2 consume (AVUI-PY-020) [SRC-A §12.5].

**Table 13.7 — Normative requirements: Python backends**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-016 | AVUI/Python MUST ship the curses (POSIX) and headless backends first, both conforming to the [file 04, §5.1] contract and both passing the shared backend conformance suite. | Backend conformance suite; Pseudo-terminal test with a VT parser | core-1.0 | [SRC-C C-07]; [SRC-A §12.4, §12.5] |
| AVUI-PY-017 | AVUI/Python MUST ship the direct ANSI/VT and Windows backends after the first tier; the Windows backend MUST follow the [file 04, §5.1.5] tiering (Console API with VT processing, ConPTY-hosted child sessions where appropriate, job objects, console input events, polling fallback, no fake SIGWINCH), and backend availability MUST be reported in the capability profile. | Backend conformance suite; CI matrix entry | staged-1.0 | [SRC-C C-07, D-11] |
| AVUI-PY-018 | Only `avui.backend.curses_backend` MUST import `curses`, and no curses object, constant, or error type MUST cross the backend boundary into any other package or the public API; the core and test corpus MUST be importable and runnable without `curses` present. | Build-target inspection (import-graph check); Unit or property test (curses-free import) | core-1.0 | [SRC-C C-07]; [SRC-A §12.4] |
| AVUI-PY-019 | The curses backend MUST render the composed canvas into one physical window (never one subwindow per widget), MUST batch commits via `noutrefresh`/`doupdate` or an equivalent, MUST use a bounded color-pair cache, MUST integrate nonblocking input with the event loop, and MUST translate all backend failures into typed `BackendError` diagnostics with operation and capability context. | Backend conformance suite; Pseudo-terminal test with a VT parser | core-1.0 | [SRC-A §12.4]; [SRC-C C-07] |
| AVUI-PY-020 | The headless backend MUST implement the full normalized backend interface and MUST expose the committed frame as a cell matrix, plain text with configurable trailing-space treatment, styled runs, and the canonical serialized display-list snapshot of [file 04, §5.2.3]. | Headless golden display-list test | core-1.0 | [SRC-A §12.5]; [SRC-C C-07] |

#### 13.3.2 Provider and CLI realization with identical schema validation

The provider abstraction, lifecycle FSM, type matrix, parsers, buffers, backpressure chain, and binding engine are owned by [file 06]; AVUI/Python realizes them natively on the §13.2.1 runtime (AVUI-PY-021). Concretely: providers execute inside provider scopes as asyncio tasks; the callable and static providers are pure-Python; the timer and channel providers use loop timers and the typed channels of [file 06, §7.2]; and the file provider uses the scoped bounded thread executor. POSIX snapshot and streaming process providers use `asyncio.create_subprocess_exec` with argv-list execution and no shell by default. Windows process providers remain asyncio-owned at the provider-scope level but await the synchronous supervisor through that same scoped bounded thread facility: this is required to create the child suspended, assign its Job Object and inherited-handle allowlist before execution, and only then resume it, preserving [file 06, §7.3.2] rather than weakening tree ownership to fit the higher-level asyncio subprocess API. Both transports inherit the executability marking and `shell: true` validation of AVUI-CFG-001/AVUI-CFG-002 ([file 06, §7.3]) and the supervision, heartbeat, and bounded-restart rules of [file 03, §4.2.5] when isolation is enabled. Parsers are total in the [file 06, §7.4] sense and are validated against the shared parser corpus, so a malformed record produces the same classification in both language realizations.

The declarative loader and CLI are realizations of [file 07] with a hard parity constraint [SRC-C N-26]: the Python loader validates `avui.app/v1` documents against the *same published JSON Schema artifacts* the C++ loader validates against, accepts YAML 1.2 and JSON as equal serializations, runs the same ten-stage validation pipeline of [file 07, §8.5.1], and emits diagnostics with the same codes, categories, and source locations. For every document in the shared valid/invalid config corpus, the validation verdict and the normalized canonical form are identical across implementations; any unavoidable difference is a declared capability-profile entry, never silent drift (AVUI-PY-022). The `avui` console entry point implements the stable-1.0 command set of [file 07, §8.6] — `run`, `validate`/`check`, `config normalize`, `config migrate`, `inspect`, `explain-layout`, `doctor`, `record`, `replay`, `version`, `schema` — with `--format json` machine-readable output where [RAT §9] requires it, and with the tooling non-execution posture of AVUI-CFG-028 (AVUI-PY-023).

**Table 13.8 — Normative requirements: provider and CLI realization**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-021 | AVUI/Python MUST realize the full [file 06] provider contract natively on the §13.2.1 runtime: providers in asyncio provider scopes; argv-list subprocess execution with no shell by default; [file 03, §4.2.5] supervision under isolation; and parsers passing the shared parser corpus with identical malformed-record classification. | Conformance parity suite; Unit or property test | core-1.0 | [SRC-C C-01, D-14]; retained items 91–95 |
| AVUI-PY-022 | The Python declarative loader MUST validate against the same published JSON Schema artifacts as AVUI/C++, MUST accept YAML 1.2 and JSON as equal serializations, MUST run the [file 07, §8.5.1] pipeline, and MUST produce identical verdicts, canonical normalizations, and diagnostic codes/source locations for the shared config corpus, with any difference declared in the capability profile. | Schema validation test; Conformance parity suite | core-1.0 | [SRC-C N-26, D-03, C-05] |
| AVUI-PY-023 | The distribution MUST install an `avui` console entry point implementing the stable-1.0 command set of [file 07, §8.6] with `--format json` where [RAT §9] requires it, and the tooling commands MUST honor the non-execution posture of AVUI-CFG-028. | Acceptance scenario run (CLI acceptance scenarios); Packaging/install test in CI | core-1.0 | [SRC-C N-26]; [RAT §9]; [SRC-A §25.8] |

### 13.4 Packaging, Extras, and Conformance

#### 13.4.1 Extras and plugin gating matrix

Optional capability enters through packaging, never through ambient imports. MCP and AHP are a feature layer [SRC-C N-46, D-27]: AVUI/Python gates them behind extras and plugins exactly as [file 10, §11.1.1] prescribes for the build gate — the core distribution has no install-time or import-time dependency on either adapter, and a minimal install excludes them entirely. Installing an extra is not enablement: the declaration gate and runtime consent gate of [file 10, §11.1.1] still apply, both adapters default to disabled, and no template, profile preset, or installer turns them on silently. Enabling an adapter whose extra is absent raises a structured `CapabilityError` naming the missing extra and the remediation (`pip install <dist>[mcp]`), rather than failing with a bare `ImportError` (AVUI-PY-024, AVUI-PY-025). Distribution names are canonical per D-35 (ADR-0005) and [file 00, §1.3.3]: the distribution is `avui` on PyPI and the extras spell as `avui[mcp]`, `avui[ahp]`, and so on in Table 13.9.

**Table 13.9 — Extras and plugin gating matrix**

| Extra / plugin | Contents | In minimal install | Runtime default | Release applicability |
|---|---|---|---|---|
| *(core, no extras)* | Runtime, headless + curses backends, core providers, widgets, loader, CLI, testing harness | Yes | Enabled | core-1.0 |
| `mcp` | MCP adapter (server + client modes) per [file 10, §11.4] | No | Disabled; requires declaration and consent gates | optional-capability |
| `ahp` | AHP adapter (embedded host + client modes) per [file 10, §11.5] | No | Disabled; requires declaration and consent gates | optional-capability |
| `http` | HTTP/REST and socket providers per [RAT §8] | No | Disabled until declared in config or code | optional-capability |
| `devtools` | Richer inspector, profiling, debug overlays per [file 13] | No | Enabled only when installed | optional-capability |
| `compat` | Legacy AVUI/AVUI2 migration adapters per [file 15] | No | Enabled only when installed | optional-capability |

The `system` provider is part of the core distribution, as required by
AVUI-DAT-010 and Table 7.7; declaring a system provider controls acquisition,
but no separately installed `system` extra gates its availability. This also
keeps AVUI-PY-021's full realization of the file 06 provider contract intact.

The dependency policy keeps the core minimal [SRC-A §32.4]. Mandatory dependencies are limited to correctness-justified libraries — display-width/grapheme handling per [SRC-C D-22], JSON Schema validation, and YAML 1.2 parsing — and every dependency, mandatory or extra, carries a published record of purpose and ownership rationale, supported version range, license review, security-update policy, and boundary tests pinning the behavior AVUI relies on; CI installs from a pinned lockfile so red resolution is reproducible (AVUI-PY-026). Packaging metadata is PEP 621 `pyproject.toml` throughout: `requires-python` per AVUI-PY-009, extras per Table 13.9, the `avui` console script per AVUI-PY-023, the `py.typed` marker per AVUI-PY-004, and both sdist and pure-Python wheel artifacts built and install-tested in CI (AVUI-PY-027).

**Table 13.10 — Normative requirements: extras, dependencies, and packaging**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-024 | MCP and AHP MUST ship as optional extras/plugins per Table 13.9, MUST be excluded from minimal installs, and the core distribution MUST have no install-time or import-time dependency on either adapter; installation of an extra MUST NOT by itself enable the adapter at runtime. | Packaging/install test in CI (minimal environment); API surface inspection | optional-capability | [SRC-C N-46, D-27]; [RAT §2] |
| AVUI-PY-025 | Declaring or enabling an MCP/AHP adapter whose extra is absent MUST raise a structured `CapabilityError` naming the missing extra and the installation remediation, and MUST NOT surface a bare `ImportError`. | Unit or property test | optional-capability | [SRC-C N-46, D-27] |
| AVUI-PY-026 | Mandatory dependencies MUST be limited to correctness-justified libraries (display width/grapheme, JSON Schema validation, YAML 1.2 parsing); every dependency MUST carry a published purpose, version range, license review, security-update policy, and boundary tests; and CI MUST install from a pinned lockfile. | Specification review; Packaging/install test in CI | core-1.0 | [SRC-A §32.4]; [SRC-C D-22] |
| AVUI-PY-027 | Packaging MUST use PEP 621 metadata declaring `requires-python`, the Table 13.9 extras, and the `avui` console script, and MUST publish sdist and pure-Python wheel artifacts install-tested in CI. | Packaging/install test in CI; Build-target inspection | core-1.0 | [SRC-C D-21, N-06]; retained item 138 |

#### 13.4.2 Parity suite, CI matrix, and test infrastructure

C++/Python parity is a release gate, not an aspiration [SRC-C D-34, N-07]. AVUI/Python runs the identical parity suite specified for AVUI/C++ in [file 11, §12.5.2]: the same headless scenarios, the same declarative config corpus, the same golden display lists, the same Unicode width/grapheme corpus, the same parser corpus, and the same acceptance scenarios of [file 15]. The golden display-list stream of [file 04, §5.2.3] is the comparison artifact: for every parity scenario, the Python and C++ committed display lists are equal, and any legitimate divergence (a backend absent from one build, a staged feature not yet shipped) exists only as a declared entry in the cross-language capability profile of [file 10, Schema 11.3] (AVUI-PY-028).

The CI matrix realizes the file 14 allocation for this implementation: the supported CPython window (3.11 and every newer supported release) cross the three first-class platforms (Linux, macOS, Windows per [SRC-C D-11]); a packaging/install leg that verifies the minimal install, each extra of Table 13.9, and the pure-Python guarantee of AVUI-PY-010; a curses-free leg proving AVUI-PY-018; and free-threaded (PEP 703) CPython builds, which are allowed-to-fail initially and must become mandatory before the support window they cover is declared stable — the concurrency invariants of [file 03, §4.2.2] are lock-discipline invariants, so the design is forward-compatible with the GIL's removal (AVUI-PY-029) [SRC-B §2.4 GIL note].

Python test infrastructure has four mandated layers (AVUI-PY-030) [SRC-B §13.2, §13.5]: unit and property-based tests (Hypothesis-class) over parsers, geometry, damage algebra, selector/predicate evaluation, and binding merge semantics; headless golden display-list tests consumed from the shared corpus; pseudo-terminal tests with a VT parser (pyte-class) validating the curses and direct-VT backends against real terminal byte streams; and benchmark gates measuring the Python column of the unified performance target table ([RAT §10]; recorded reference environment per [file 15]) — idle CPU, key-to-visible latency, incremental and full frame times, virtualized-table paint, and shutdown latency.

**Table 13.11 — Normative requirements: parity, CI, and test infrastructure**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-PY-028 | AVUI/Python MUST pass the identical parity suite as AVUI/C++ per [file 11, §12.5.2] — same headless scenarios, config corpus, golden display lists, Unicode corpus, parser corpus, and acceptance scenarios — with differences existing only as declared capability-profile entries. | Conformance parity suite | core-1.0 | [SRC-C N-07, D-34] |
| AVUI-PY-029 | CI MUST cover the supported CPython window on Linux, macOS, and Windows; MUST include packaging/install legs for the minimal install and each Table 13.9 extra, a curses-free leg, and free-threaded (PEP 703) builds allowed-to-fail initially and mandatory before their covered window is declared stable. | CI matrix entry | core-1.0 | [SRC-C D-11, D-21]; [SRC-B §13.5] |
| AVUI-PY-030 | The Python test infrastructure MUST include property-based tests over parsers/geometry/damage/selectors/bindings, headless golden display-list tests from the shared corpus, pseudo-terminal tests with a VT parser for terminal backends, and benchmark gates against the Python column of the [RAT §10] target table. | Unit or property test; Pseudo-terminal test with a VT parser; Performance gate | core-1.0 | [SRC-B §13.2, §13.5]; [RAT §10] |

### 13.5 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Initial draft of chapter 13 per outline §13 and ratifications: package/module layout with architecture-test-enforced dependency rules, curated typed public surface, stable/provisional/internal classification, side-effect-free bootstrap, structured exceptions, and stdio discipline (Table 13.1, Table 13.2); Python 3.11+ floor and pure-Python install guarantee (Table 13.3); asyncio-native realization of the file 03 queue/scope/task model with bounded thread/process executors (Table 13.4, Table 13.5), the safe sync wrapper with the asyncio/sync provider-to-table worked example (Table 13.6); backend shipping order with the sealed curses boundary (Table 13.7); provider/CLI realization with shared-JSON-Schema validation parity (Table 13.8); extras/plugin gating matrix with MCP/AHP excluded from minimal installs (Table 13.9), dependency and packaging policy (Table 13.10); parity suite, CI matrix including free-threaded builds, and four-layer test infrastructure (Table 13.11). | AVUI-PY-002…030 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Review revision pass 1 (editorial; no normative change): lowercased the non-normative "must not" in the Table 13.1 `avui.config` layout row with an explicit AVUI-PY-002 cross-reference; replaced the nonexistent file 00 staging citation in the Table 13.1 `avui.widgets` row with `[RAT §2]`; corrected the two AVUI-PY-001 allocation citations to `[file 01, §2.4.2]` (Table 2.9); added files 11 and 13 to the document-control dependency list; added a sentence to the §13.2.2 worked example stating that `app.bind` resolves against Schema 7.2 of [file 06, §7.6.2] with schema defaults and pre-terminal-mode validation failure per AVUI-DAT-032. | none (no canonical requirement ID added, removed, or altered) | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-02 | Integration revision pass 2 (mechanics clarification; no normative change): scoped Windows process ownership is expressed as a provider-scope asyncio task awaiting the bounded `run_blocking` facility around the existing suspended-create → Job-assign → resume supervisor, while POSIX retains native `asyncio.create_subprocess_exec`. This resolves the former prose conflict between naming one high-level asyncio transport for every platform and file 06's stronger mandatory pre-execution Windows tree ownership. | AVUI-PY-021 (clarified, not changed) | implementation reconciliation / pending Stage 4 review |
| 1.0.0-draft.0 | 2026-09-02 | Integration revision pass 3 (applicability correction; no requirement-ID change): removed the contradictory `system` optional-extra row from Table 13.9. The provider is core under AVUI-DAT-010/Table 7.7 and is required by AVUI-PY-021; its platform APIs require no separately installed Python distribution extra. | AVUI-DAT-010, AVUI-PY-021, AVUI-PY-027 (applicability reconciled) | implementation reconciliation / pending Stage 4 review |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
