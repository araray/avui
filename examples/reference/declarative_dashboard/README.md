# Declarative dashboard — AVUI reference application

Table 16.14 row "Declarative dashboard": one `avui.app/v1` document
(`dashboard.yaml`) runs end to end with **zero application code** under
both runners — the Python CLI (`avui run`) and the native runner
(`avui-run run`). The document composes static, scripted-test, and file
providers; model- and widget-target bindings with restricted-grammar
transforms and validation; dock/split/stack/frame containers; gauges; a
bounded table; a status bar; commands and keymaps.

Scenario families (AVUI-DOC-013): **AC-CONFIG** (zero-code document,
profile/trust gates; AC-08 shapes).

The richer multi-provider declarative dashboards under
`examples/declarative/` (process_monitor, disk_usage, git_activity,
environment_browser, user_accounts, live_stream) remain the primary
gallery for command-backed documents; this app pins the zero-code
config/trust/CLI path for one deterministic document.

## Run (Python)

```sh
cd examples/reference/declarative_dashboard   # file provider path is document-relative
avui run dashboard.yaml --render-once --profile dashboard --trust trusted
avui validate dashboard.yaml
avui inspect dashboard.yaml
avui explain-layout dashboard.yaml
```

`--render-once` prints one deterministic plain-text frame (the loading
presentation: providers have not delivered yet at frame time).

## Run (C++)

```sh
avui-run run dashboard.yaml --render-once --profile dashboard --trust trusted
avui-run validate dashboard.yaml
avui-run explain-layout dashboard.yaml
```

Both runners produce the **identical** render-once frame — asserted by
the acceptance pack (`tests/acceptance/reference_apps_r1/`) against
`fixtures/dashboard-render-once.txt`.

## Zero-code trust path

`fixtures/trust-command.yaml` requires the `process.execute` capability:

- default (restricted): both runners refuse with
  `AVC-REGISTRY-PROFILE-DENIED` and a nonzero exit;
- `--profile dashboard --trust trusted`: the document runs;
- `avui inspect`/`validate` are inspection-only and never execute the
  provider.

## Deterministic tour and recording

The interactive `record` subcommand requires a terminal session, so the
deterministic tour is driven through the public library host on a
VirtualClock (`cpp/record_tour.cpp`, standalone consumer of
`AVUI::core` + `AVUI::config`):

```sh
cmake -S examples/reference/declarative_dashboard/cpp -B build/ref-declarative \
      -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
cmake --build build/ref-declarative
./build/ref-declarative/record_tour $PWD/dashboard.yaml --record recording/dashboard-tour.json
ctest --test-dir build/ref-declarative --output-on-failure
```

The tour observes the scripted health walk (settled -> degraded ->
error -> recovered -> stale) and writes a deterministic
`avui.record/v1` fixture; the stage report is verified against
`fixtures/declarative-tour-stages.json`.

## Layout

- `dashboard.yaml` — the single application document (both runners)
- `cpp/record_tour.cpp`, `cpp/CMakeLists.txt` — deterministic tour/recording harness
- `fixtures/repair-log.jsonl` — file-provider input
- `fixtures/trust-command.yaml` — trust-posture probe document
- `fixtures/dashboard-render-once.txt` — canonical render-once frame (both runners)
- `fixtures/declarative-tour-stages.json` — deterministic tour stages
- `recording/dashboard-tour.json` — `avui.record/v1` fixture (native host)
