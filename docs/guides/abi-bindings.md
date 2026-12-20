# C ABI and language bindings

[![Crossing the ABI boundary](../assets/diagrams/abi.svg)](../assets/diagrams/abi.png)

The C facade carries a versioned ABI for consumers in other languages. Names are frozen
by ADR-0005; the ABI's authority is the manifest
(`cpp/abi/avui_c_abi.json`) and the acceptance corpus
(`cpp/tests/abi/run_tests.sh`), which the AC-16 pack drives end-to-end.

## The C ABI (`avui_c`)

- [cpp/include/avui/c/avui_c.h](../../cpp/include/avui/c/avui_c.h) — the single public facade; the version
  script generated from the manifest is the symbol audit, so the exported
  set can never grow silently.
- Ownership follows the facade's rule: buffers and handles returned by
  `avui_*` calls belong to the caller only when documented; the
  hostile/ownership/version/callback/error corpus (AVUI-ABI-001…010)
  proves the boundaries, including dual-major simulation and additive
  evolution checks on the manifest.
- No exception ever crosses the boundary; failures return typed error
  codes with bounded context.
- `avui_session_resize` (fee0fc9) drives resize from the embedder's
  side: it reports the size the runtime actually adopted (bounded
  settle) and refuses structurally — `terminal.resize_unsupported`
  when the backend lacks the capability, `abi.invalid_argument` on zero
  dimensions, `terminal.not_acquired` once the session is released.
  Release and re-acquire is a supported cycle: the runtime rebirths a
  terminated application under the same identity, so a released handle's
  slot can be re-acquired.

Local proof: `bash cpp/tests/abi/run_tests.sh` (gtest suite + pure-C
C11 consumer + symbol audit + manifest checks). It is self-contained —
no CMake tree required — and now resolves `libyaml-cpp` via `ldconfig`
and prefers the newer nlohmann on hosts with an old system copy.

## Reproduce a six-language comparison

Each program writes a deterministic report. Use
[the parameterized test](../../python/tests/test_polyglot_examples.py)
to see exactly which runners participate and how bytes are compared.
First stage the shared objects. Rust also looks for a static archive via
[its build script](../../bindings/rust/avui-sys/build.rs). On the Linux
audit host the staging script needed the CLI include directory as well as
the generated catalog headers. Start at the repository root with a configured
CMake build and a Python environment containing pytest.

```sh
bash bindings/scripts/stage-native.sh
AVUI_GENERATED_INCLUDE="$PWD/build/cpp/generated" CPLUS_INCLUDE_PATH="$PWD/cpp/apps" \
  bash bindings/rust/scripts/build_native.sh
export AVUI_C_LIB_DIR="$PWD/bindings/rust/target/native"
bash bindings/c/run_one.sh 03_headless_terminal
bash bindings/rust/run_one.sh 03_headless_terminal
python -m pytest -q python/tests/test_polyglot_examples.py -rs
```

The runners live under `bindings/{c,rust,go-cgo,java,node,pascal}`.
The test skips a missing toolchain or runner. Check the skip list before
claiming six-language coverage. The full matrix has 30 cases.

| Program | First thing to check when bytes drift |
|---|---|
| `01_boot_probe` | Library path, ABI version and the staged binary |
| `02_event_bus` | Subscription lifetime and event order |
| `03_headless_terminal` | Width, padding, newlines and release order |
| `04_contracts` | Which layer validates the input and projects the error |
| `05_diagnostics` | Bounded status and diagnostic text |

A cold shared build may outlast the test's 90-second per-process limit.
Run staging separately and keep the archive and headers from the same checkout.
If Rust reports unresolved `avui_error_*` symbols, inspect `AVUI_C_LIB_DIR`
and the presence of `libavui_c.a`. For cgo, check `go env GOROOT` and that
the selected `go` binary belongs to that tree. The Go client that loads
the shared library is [go-cgo](../../bindings/go-cgo/).

## C# (`bindings/dotnet`)

P/Invoke over the shared library staged by `scripts/build-native.sh`;
`dotnet test` runs the suite (verified x86_64 by AC-16).

## Swift (`bindings/swift`)

Implemented against the exact headers and manifest;
compiler-verified on the owner host since the B07 closure (db9feee):
Swift 6.1 builds the package, the 10-test XCTest suite passes, and the
ARC headless example runs green through the AC-16 pack. (An earlier
revision of this guide recorded the missing toolchain as a truthful
absence — the AVUI-ABI-001 partial clause — which the owner's
toolchain install closed.)

## Out-of-process host

[The pure-Go host client](../../bindings/go-host/) talks to a child using
a framed protocol. Its [build script](../../bindings/go-host/scripts/build-host-child.sh)
links the [host test child](../../cpp/tests/host/host_child_main.cpp).
It expects native archives including the adapter library. Set `AVUI_LIBDIR`
when they are outside `build/cpp`. Enabling adapters builds the adapter
library. The normal CMake installation does not supply a production
`avui-host` executable.

When assessing a deployment, exercise the handshake and admission limit,
disconnect the peer with an operation pending and check who reaps the child.
The native [process tests](../../cpp/tests/host/test_host_process.cpp)
exercise failure paths. A successful loopback with the helper establishes
framing compatibility for that fixture.

## What to read next

- `docs/reference/api-cpp.md` — the classified C++ surface the facade wraps
- `tests/acceptance/ac16_abi_bindings/` — the acceptance evidence
