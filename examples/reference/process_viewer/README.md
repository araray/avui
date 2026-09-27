# Process viewer — AVUI reference application

Table 16.14 row "Process viewer": a Table over a keyed TableModel with
multi-column sorting and substring/regex filtering, selection and cursor
stability across sort/filter/replace (AVUI-DAT-031 — selection keys and
cursor identity survive reorders), and cancellation of slow probes: the
scripted probe times out with the §7.3.2 kill sequence and is cancelled
mid-flight by an explicit provider stop.

Scenario families (AVUI-DOC-013): **AC-DATA**, **AC-INPUT**.
The scripted tour is the AC-05/AC-07 fixture shape: empty -> loading ->
populated -> sorted (cpu desc, pid asc) -> keyboard selection ->
re-sorted (selection keys unchanged) -> filtered -> updated snapshot ->
degraded sample -> probe timeout -> recovered -> stale -> cancelled ->
too-small -> recovered.

## Run (Python)

```sh
python3 examples/reference/process_viewer/python/process_viewer.py
```

Options: `--format json`, `--record tour.json`.

The Python realization selects an inline sort executor (a subclass of
the public `TransformExecutor`) so sort completion lands at a
deterministic virtual time; production surfaces keep the bounded
off-writer default, whose behavior is covered by the table engine's own
tests.

## Run (C++)

```sh
cmake -S examples/reference/process_viewer/cpp -B build/ref-process-viewer \
      -DCMAKE_BUILD_TYPE=Debug -DAVUI_DIR=<avui-install>/lib/cmake/AVUI
cmake --build build/ref-process-viewer
./build/ref-process-viewer/process_viewer --format json
```

The C++ realization uses the default bounded sort executor and settles
its completion through the runtime queue before each observation
(sort counters `completed >= submitted`).

## Headless test

```sh
ctest --test-dir build/ref-process-viewer --output-on-failure
```

`reference_process_viewer_tour` runs the deterministic tour;
`reference_process_viewer_fixture` verifies the byte-exact stage report
against `fixtures/process-viewer-tour-stages.json`. The Python and C++
tours emit **byte-identical** stage reports for this fixture, asserted
from both sides by the acceptance pack (`tests/acceptance/reference_apps_r1/`).

## Layout

- `python/process_viewer.py` — Python realization (public `avui` package)
- `cpp/process_viewer.cpp`, `cpp/CMakeLists.txt` — C++ realization
- `fixtures/process-viewer-tour-stages.json` — shared stage fixture
- `recording/process-viewer-tour.json` — deterministic `avui.record/v1` fixture
