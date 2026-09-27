# Log viewer — AVUI reference application

Table 16.14 row "Log viewer": a bounded StreamModel fed by a scheduled
provider, a virtualized ListView with budget-bounded regex filtering
(AVUI-DAT-021/022 — a catastrophic pattern aborts with the run-level
"pattern too slow" error instead of hanging), the eviction marker under
sustained flood, and safe export with secret-field redaction
(AVUI-SER-014..018).

Scenario families (AVUI-DOC-013): **AC-DATA**, **AC-SEC**.
The scripted tour is the AC-07/AC-11 + AC-SEC fixture shape: empty ->
loading -> streaming -> regex filter -> budget-exceeded filter -> flood
overflow with counted drops -> health provider degraded -> scrolled off
tail (eviction marker visible) -> too-small -> recovered -> export.

## Run (Python)

```sh
python3 examples/reference/log_viewer/python/log_viewer.py
```

Options: `--format json`, `--filter PATTERN`, `--live FILE` (tail a real
file through a FileProvider), `--export out.csv` +
`--export-format csv|tsv|json|jsonl|markdown|text`, `--record tour.json`.

## Run (C++)

```sh
cmake -S examples/reference/log_viewer/cpp -B build/ref-log-viewer \
      -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
cmake --build build/ref-log-viewer
./build/ref-log-viewer/log_viewer --format json
```

## Headless test

```sh
ctest --test-dir build/ref-log-viewer --output-on-failure
```

`reference_log_viewer_tour` runs the deterministic tour;
`reference_log_viewer_fixture` verifies the byte-exact stage report
against `fixtures/log-viewer-tour-stages.json`. The Python and C++ tours
emit **byte-identical** stage reports for this fixture, asserted from
both sides by the acceptance pack (`tests/acceptance/reference_apps_r1/`).

## Layout

- `python/log_viewer.py` — Python realization (public `avui` package)
- `cpp/log_viewer.cpp`, `cpp/CMakeLists.txt` — C++ realization
- `fixtures/log-viewer-tour-stages.json` — shared stage fixture
- `recording/log-viewer-tour.json` — deterministic `avui.record/v1` fixture
