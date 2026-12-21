# Working on AVUI

Start with the [architecture map](docs/guides/architecture.md) and
[installation instructions](docs/guides/getting-started.md). Run the
smallest example that exercises your change before editing it. For a
rendering problem, record the terminal size, effective color depth, runner
version and the input sequence. Replace personal data with a small fixture.

## Choose a check

| Changed area | First check | What to compare |
|---|---|---|
| Widget or layout | Run `python examples/components/gallery.py frame` and the matching [C++ example](examples/components/) | Inspect the same rectangle and state on both backends. Compare text, then color and focus. |
| YAML, validation or commands | Run `avui validate examples/hello.yaml` and `build/cpp/avui-run validate examples/hello.yaml` | Check the diagnostic path on invalid input and the visible frame on valid input. |
| Scheduling and delivery | Run `python docs/demos/handoff.py` | Verify what reached the writer and the committed frame. |
| Examples and documentation | Run `python examples/components/build_manual.py --check` | Edit the generator or source program when a generated page changes. |

Give a bug fix a regression test. Include the steps to reproduce, expected
result, host OS and any untested backends when proposing a change. Keep
fixtures deterministic and avoid live network dependencies in examples.

## Repository layout

| Path | Contents |
|---|---|
| `cpp/` | C++17 implementation (`avui_core`, `avui_config`, `avui_terminal`, `avui_adapters`, `avui_c` C ABI, `avui-run` CLI) |
| `python/` | Python 3.11+ implementation (library + `avui` CLI) |
| `bindings/` | C, Rust, Go, Java, Node, Free Pascal, C#, Swift and the pure-Go host client |
| `docs/specs/` | Normative specification master set (17 files) |
| `docs/decisions/` | ADRs (process mandated by spec §1.2.3) |
| `docs/guides/` | [User guides](docs/guides/README.md) |
| `docs/reference/` | Generated reference documentation |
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

CMake exposes `AVUI_BUILD_TESTS` (ON), `AVUI_BUILD_EXAMPLES` (ON),
`AVUI_BUILD_ANSI_VT` (ON), and `AVUI_BUILD_ADAPTERS` (OFF for minimal builds). Disabling ANSI/VT removes only interactive
terminal acquisition. The `avui-run` command still builds with validation, safe
mode, render-once, layout explanation, and doctor support. The retired
`AVUI_ENABLE_CONFY` option is rejected because AVUI's canonical
configuration pipeline does not use `confy-cpp`. There is no
`AVUI_ENABLE_MCP` option; the MCP and AHP adapters (spec 10/11) are
implemented but opt-in at build time via `AVUI_BUILD_ADAPTERS`.

For isolated checks and complete suite commands see
[verification](docs/guides/testing.md). The binding fixtures require native
staging before first use. Check both failed and skipped cases on your host.

## Dependencies (git submodules)

| Submodule | Used for | Consumed by |
|---|---|---|
| `vendor/confy-cpp` | C++ configuration reference checkout | Optional development reference |
| `vendor/confy` | Python configuration reference checkout | Optional development reference |
| `vendor/cmcpd` (`libcmcp`) | Reference checkout for MCP | The CMake adapter target is gated by `AVUI_BUILD_ADAPTERS` |

A normal clone is sufficient to run the examples in the
[quick start](README.md#quick-start). Configuration uses `yaml-cpp` and
`nlohmann_json` in C++. Python declares its dependencies in
[pyproject.toml](python/pyproject.toml). If you work on an optional
integration, fetch only the reference checkout you need and have access to.

## Implementation and release records

The [specification](docs/specs/) and [decision records](docs/decisions/)
describe contracts and changes to them. The [implementation matrix](docs/progress_matrix.md)
tracks 798 requirements. The [release journal](docs/release-journal.md)
records results from particular builds. Repeat a check on your own host
before relying on a historical platform result. The
[naming decision](docs/decisions/ADR-0005-od01-package-release-naming.md)
explains the source version and qualification process.

## Build the preview downloads

From a clean checkout, use the preview tag and an empty output directory
outside the repository. For example, with `OUT` pointing at that directory,
run the following commands.

```sh
python examples/components/build_manual.py --check
python scripts/preview_kit.py v1.0.0-rc.1 "$OUT"
(cd "$OUT" && sha256sum -c SHA256SUMS)
```

Extract the ZIP and open `docs/reference/components.html` locally. Check
search, switch languages, open a YAML file and validate the extracted
`examples/hello.yaml`. The book uses local media and links to the tag
for further reading. The PDFs contain the printable reference card and
Trama identity. The kit contains no binary package and makes no registry
upload. Use the [release journal](docs/release-journal.md) to review the
separate qualification requirements for a distribution.

## Build the Python release candidate

`scripts/build_pypi_preview.py` reads the tagged Python sources with
`git archive`. The build uses the packaging script and PyPI description
from the current checkout. It stamps the PEP 440 version and matching
API manifest, SPDX record and build identity in temporary storage.
The checkout keeps its development version.

Use Python 3.11+ in an isolated packaging environment. Set `OUT` to an
empty directory outside the checkout. These commands build the source
distribution and then the wheel from that archive, without publishing.

```sh
python -m pip install build "setuptools>=77.0.3" wheel twine
python scripts/build_pypi_preview.py v1.0.0-rc.1 "$OUT"
```

The script runs `twine check --strict` on both files. Compare two builds,
verify the installed license and run `avui version --format json` in a
clean environment. Check that the package version matches the tag and
the build identity is present. Run the example in the package description
before submitting the files. After publication, compare both SHA-256
digests with the index and test both installation paths with a fresh
environment for each.
