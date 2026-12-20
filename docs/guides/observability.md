# Observability and developer tooling guide

[![Locating latency in a frame](../assets/diagrams/observe.svg)](../assets/diagrams/observe.png)

AVUI is infrastructure used to build other applications; its own behavior
must be inspectable without attaching a debugger. This guide covers the
observability pipeline — structured logs, metrics, traces, frame stats,
provider health, the debug overlay, the inspector, time travel, telemetry,
the audit log, crash reports, and `doctor`.

One pipeline, many surfaces: signals originate in the runtime, flow to the
injected diagnostics sink, and are projected onto the surfaces below. Every
buffer in the pipeline is bounded, high-frequency signals are samplable, and
collection is disableable with near-zero overhead.

Companion guides: [persistence.md](persistence.md) for where recordings and
audit data live on disk, [security.md](security.md) for redaction policy,
[portability.md](portability.md) for what `doctor` reports per environment.

## The signal matrix

| Signal | Content | Bound (tested default) | Surfaces |
| --- | --- | --- | --- |
| Structured logs | 14 named loggers with structured fields | 4,096-entry ring per category; sampling for `render`/`input` | Diagnostics sink → file, overlay, `inspect` |
| Metrics | Counters, gauges, fixed-bucket histograms (catalog below) | bounded series; collection disableable | Control plane, overlay, `doctor` |
| Traces | `traceId` threading input → event → command → invalidation → layout → paint → commit | bounded trace buffer; sampling | Inspector event view; replay correlation |
| Frame stats | Per-frame stage durations, damaged-region sizes | sliding window of 240 frames | Overlay; inspector; telemetry |
| Provider health | State, latency, errors, staleness, retries per provider | fixed windows; counters only | Inspector providers view; `doctor` |
| Invalidation diagnostics | Invalidation class + originating call site (debug builds) | bounded history (1,024) | Inspector invalidations view; traces |
| Time travel | Recent events, provider deltas, ticks, frames | 1,024 / 1,024 / 120 | Overlay scrubbing; headless scripting |
| Crash reports | Sanitized bundle on fatal paths | metadata-only payloads | State directory; diagnostics pointer |

### The named loggers

The closed category set (`avui.observability.logs.LogCategory`):
`avui.lifecycle`, `avui.input`, `avui.event`, `avui.command`, `avui.focus`,
`avui.layout`, `avui.render`, `avui.backend`, `avui.provider`,
`avui.binding`, `avui.config`, `avui.persistence`, `avui.plugin`,
`avui.performance`. Levels are `debug < info < warning < error`, default
`info`; `render` and `input` support sampling. Each category keeps a bounded
ring with deterministic eviction accounting.

The CLI routes its own diagnostics through the same discipline: the global
`--log PATH --log-level {debug,info,warning,error}` flags open the injected
sink before any handler runs. Verified:

```sh
$ avui doctor --log doctor.log --log-level debug
$ cat doctor.log
info command doctor started
info command doctor finished
```

An unopenable log target is a usage/environment fault (exit 2) raised before
any terminal acquisition.

### The metric catalog

The frozen metric name set (`avui.observability.metrics.METRIC_CATALOG`),
grouped:

- Queues: `avui.queue.depth`, `avui.queue.max`, `avui.queue.accepted`,
  `avui.queue.coalesced`, `avui.queue.dropped`, `avui.queue.missed`,
  `avui.queue.overflow_collapsed` (by lane).
- Events/frames: `avui.events.count`, `avui.frames.count`,
  `avui.frames.full_frame`, `avui.frames.duration`,
  `avui.frames.stage.{style,layout,paint,diff,commit}`,
  `avui.frames.changed_cells`, `avui.frames.damage_regions`.
- Invalidation: `avui.invalidation.count` (by class and source).
- Providers: `avui.provider.{latency,errors,stale_ms,retries}`.
- Commands: `avui.command.{count,duration,failures}`.
- Tasks: `avui.tasks.count`, `avui.tasks.cancellation_ms`.
- Widgets: `avui.widgets.{count,mounted_depth,virtualized_items}`.
- Configuration reload: `avui.config.reload.count` (by outcome and delta
  class `live_safe`/`provider_restart`/`view_rebuild`/`restart_required`),
  `avui.config.reload.{apply_ms,rollback_ms}`, `avui.config.generation`.
- Models: `avui.model.buffer.{capacity,ingested,dropped,summarized}`,
  `avui.model.{malformed,key_collisions}`.
- Tag telemetry: `avui.telemetry.{frame_paint_ms,provider_errors,
  invalidations,events}` (by query).

Closed dimension sets are enforced (lane, invalidation class, reload
outcome/delta class); open dimensions are bounded by cardinality. Histograms
use fixed bucket profiles (`duration_ms`, `count`).

### Correlation

Commands, provider requests, and frames carry correlation IDs threading the
pipeline stages; the trace id joins the audit records (`avui.audit/v1`
carries a mandatory `traceId`) and replay correlation. Trace ids are
prepared/validated centrally (`avui.observability.traces`) with a bounded
trace buffer per session.

## `doctor`

`doctor` is a read-only environment diagnostic (never mutating, never
terminal-acquiring). Verified output on a headless host (abridged):

```
$ avui doctor
AVUI doctor: degraded
  environment: {"framework":{"unicode_data_source":"unicodedataplus",
    "unicode_data_version":"15.1.0", …},"implementation":{"name":"AVUI/Python",
    "package_version":"0.0.0","runtime":"CPython 3.12.13 …"}, …}
[warning] terminal.capabilities: standard input and output do not provide an interactive terminal
  details: {"capabilities":{"$schema":"avui.caps/v1", …, "color":{"level":"truecolor"},
            "size":{"height":24,"width":80}, …}}
  remediation: run from a terminal with usable input/output, or use --render-once for plain text
[warning] backend.availability: only the headless backend is currently usable
[warning] paths.permissions: one or more config/state paths are unusable
[ok] persistence.policy: snapshot bounds and private POSIX storage policy are available
[not-configured] plugins.hygiene: no plugin paths are configured
[not-configured] secrets.reachability: no process-wide secret provider is configured for the standalone CLI
```

Each check reports `[ok]` / `[warning]` / `[not-configured]` with structured
`details` and a remediation line. `--format json` emits the machine-readable
report; its `capability_profile` block reproduces the control-plane surface
(envelope versions, the 17 advertised operations, the grant vocabulary, and
the max envelope size 262,144). `--plugin-path` adds plugin hygiene checks
(see [plugins.md](plugins.md)). The native runner has the same command
(`avui-run doctor`) with the same check set; its environment block reports
`AVUI/C++` with the bundled Unicode tables.

## `inspect`: the headless inspector

`avui inspect CONFIG` is the headless projection of the in-application
inspector. Verified:

```
$ avui inspect examples/hello.yaml
inspection: examples/hello.yaml
status: valid
profile: core
trust: inspect-only
classification: executable
sections (7):
  application: mapping (3)
  bindings: sequence (1)
  …
references (6):
  /bindings/0/source: provider:greeting -> provider:greeting
  …
graph: 1 providers / 0 dependencies, 0 models / 0 host edges, 1 bindings
provenance: 44 nodes across 1 files
```

`--format json` returns the full structured report (`ok`, `sections`,
`references`, `graphs`, `provenance`, `construction_plan`, `control`,
`diagnostics`, `trust`, `classification`, `capability_profile`). Inspection
is inert: no providers start, no plugins import, no terminal is acquired.

The in-application inspector presents nine synchronized views over the live
application — **tree** (ids, types, tags, lifecycle states), **tags**
(per-node tags with provenance, live query plans, and the telemetry lane:
the bounded tag-telemetry overlay labels with their visible omission
counter, rendered lane-first), **styles** (resolved
values with source and precedence chain), **layout** (geometry, clipping,
measure/arrange results), **focus** (path, scopes, tab order), **providers**
(health), **bindings** (graph, values, freshness, errors), **events**
(bounded stream with correlation ids), **invalidations** (bounded history) —
built from `avui.control.inspector`. Three interactions make it a debugging
tool: tag-query filtering of any view, hit-test node selection (a cell
resolves to the node that would receive events there), and why-explanations
(the full style precedence chain with the winning source location; the
measure/arrange inputs and constraints that produced a geometry). Inspector
reads flow through the same control-plane envelope as external agents —
there is no privileged introspection channel, which keeps the semantic tree,
the CLI, and the overlay consistent by construction.

## The debug overlay

The overlay projects frame-local debug layers; the closed eight-kind set
(`avui.observability.overlay.OverlayKind`): `layout-boxes`,
`clip-rectangles`, `focusability`, `damaged-regions`, `repaint-heatmap`,
`cell-width-anomalies`, `z-order`, `hit-test-targets`. Overlay data is
frame-local with no retention, rendered by `avui.observability.overlay_render`
onto the ordinary pipeline. In the Python distribution the richer overlay
surfaces are gated behind the `devtools` extra name (`pip install
avui[devtools]`; the gate reports capability truth — the modules are present
in a full source checkout).

## Time travel

The bounded time-travel buffer (`avui.observability.time_travel`) captures
recent normalized input events, provider deltas, scheduler ticks, and
display-list frames — defaults 1,024 events / 1,024 provider deltas / 120
frames, each configurable downward. The redaction pipeline runs before
entry, so enabling it never retains secrets. Scrubbing moves a cursor:
interactively in the debug overlay (step backward/forward through frames
with their causative events) or headlessly (`scrub_to_seq`,
`scrub_backward`, `evidence_window(count)` to dump the frames before a
divergence as scenario evidence). `save(...)` finalizes the buffer into a
valid `avui.record/v1` envelope — see [persistence.md](persistence.md) for
the recording format.

## Telemetry and the audit log

Tag-scoped telemetry series (`avui.telemetry.*` metrics above) are emitted
into the same metrics pipeline, displayed in the debug overlay, and queryable
through the control plane, so "frame cost aggregated over `@agent:planner`"
is answerable from the same pipeline as every other metric. Queries carry
bounded identity and results are projected without leaking node content.

The operator audit log records consequential local actions as digest-chained
`avui.audit/v1` records in JSONL segments — see
[persistence.md](persistence.md) for the storage envelope, retention bounds,
and the verified on-disk layout. Redaction runs before any audit write;
`payloadDigest` commits to pre-redaction payloads without storing them.

Both devtools surface the same telemetry projection: the inspector's tags
view renders it in its telemetry lane, and an embedding host can pass the
engine's `avui.telemetry/v1` snapshot to `doctor`
(`build_doctor_report(telemetry=…)` in Python, the `telemetry_snapshot`
argument of the native `avui::cli::build_doctor_report`) to get the bounded
`telemetry` check — active queries, overlay labels, omission counter, and
query-error accounting — next to the runtime diagnostics summary.

### Shipped exporters

Audit export has exactly one extension seam: the unified plugin registry's
`serializers` kind. AVUI ships one exporter artifact through it, in both
realizations — the JSONL audit exporter (`serializer:avui.export.audit-jsonl`,
framework origin `avui-core`):

- Python: `avui.observability.exporters.make_jsonl_audit_sink(path)` builds
  the sink directly; `register_builtin_exporters(registry,
  jsonl_destination=path)` registers it through the seam and
  `avui.observability.export_seam.attach_audit_sink` resolves it like any
  third-party sink.
- C++: `avui::observability::make_jsonl_audit_sink(path)`,
  `register_builtin_audit_exporters(registries, path)`, and
  `attach_audit_sink(registries, name)` are the parity surface.

The sink appends the canonical serialization of every delivered record as
one JSON line per record, flushes per batch, and never creates paths — the
destination's parent directory must exist, and retention of the exported
file is host policy (it is delivery, not storage: the durable store is the
digest-chained audit log itself). Destination problems fail fast at sink
construction or resolution; I/O failures mid-delivery propagate to the
emitter, whose producer boundary contains them with the bounded
`observability.audit_write_contained` diagnostics.

## Crash reports and diagnostics export

Fatal paths produce a sanitized `avui.crash/v1` bundle: application and
framework versions, platform, terminal profile, lifecycle state at failure,
a bounded recent-event trace (event limit 64, exception limit 16,
`payloadPolicy: metadata-only` — full widget text and provider payloads are
excluded because they may contain secrets), and the sanitized exception
chain with stable codes, categories, remediation, and retry-safety flags.

Verified: running an interactive document without a terminal writes the
crash report into the application's state directory and prints its path
(`avui: fatal error; crash report:
~/.local/state/avui/<app>/<app>.crash.json`); the report's first exception
entry carries `code`, `category`, `summary`, `detail`, `remediation`,
`retrySafe`, `sanitized: true`.

Safe mode exposes two additional artifacts (`avui run --safe-mode`):
`--crash-report PATH` writes the crash bundle to an explicit location, and
`--export-diagnostics PATH` writes an `avui.diagnostics/v1` bundle whose
top-level keys are `application`, `configuration`, `crashReport`,
`runtimeServices`, `schema`, `terminal` (verified). Both flags require
`--safe-mode`.

## Where the code lives

| Area | Python | C++ |
| --- | --- | --- |
| Logs / metrics / traces | `python/avui/observability/{logs,metrics,traces}.py` | `cpp/include/avui/observability/` |
| Frame stats | `python/avui/observability/frame_stats.py` | same tree |
| Overlay (+render) | `python/avui/observability/{overlay,overlay_render}.py` | same tree |
| Time travel | `python/avui/observability/time_travel.py` | same tree |
| Telemetry | `python/avui/observability/{telemetry,telemetry_projection}.py` | same tree |
| Inspector | `python/avui/control/inspector.py` | `cpp/include/avui/control/inspector.hpp` |
| Doctor | `python/avui/tools/doctor.py`, `python/avui/doctor.py` | `cpp/apps/avui_doctor.cpp` |
| Audit producers | `python/avui/observability/audit_producers.py` | `cpp/include/avui/observability/` |
| Crash reports | `python/avui/persistence/crash_report.py` | `cpp/include/avui/persistence/crash_report.hpp` |
