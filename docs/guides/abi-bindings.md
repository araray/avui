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
From the repository root, run the whole comparison with an environment
that has AVUI and pytest installed.

```sh
python -m pytest -q python/tests/test_polyglot_examples.py -rs
```

The session fixture builds the core, configuration and C facade libraries
once. It checks the three files in `bindings/.native` and the revision
in `staging.stamp` before running the programs. A cold build has its own
1,800-second limit, adjustable with `AVUI_STAGING_TIMEOUT`. Each example
still gets 90 seconds. This keeps a compiler failure separate from a
hung example. For a single manual comparison on Linux, use the same
shared directory in Rust.

```sh
bash bindings/c/run_one.sh 03_headless_terminal
AVUI_C_SHARED_DIR="$PWD/bindings/.native" bash bindings/rust/run_one.sh 03_headless_terminal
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

The default [Rust build](../../bindings/rust/avui-sys/build.rs) still
uses a static archive for consumers. After staging, run
`bash bindings/rust/scripts/build_native.sh`. The recipe includes the
CLI headers and discovers the generated catalogs in the staged or
default build. A custom catalog directory can be specified through
`AVUI_GENERATED_INCLUDE`. For cgo, the runner asks for one valid
`GOROOT` under the C locale and uses that toolchain’s own binary.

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

A POSIX build with the CLI and ANSI/VT backend enables the
[production child](../../cpp/apps/avui_host.cpp). CMake installs
`avui-host` beside `avui-run`. A launcher starts it with the YAML file
as the first argument and passes a connected local socket. Add
`--headless` to operate without a controlling terminal.

| Phase | What the parent and child exchange |
|---|---|
| Launch | The [native spawner](../../cpp/include/avui/host/process.hpp) passes a socketpair descriptor and the expected parent PID. In stdio mode the channel is a full-duplex socket on fd 0 |
| Negotiate | Send a Schema 4.1 HELLO with role `host-client`, version `1.0`, `codec:json` and the requested read grants. Check the WELCOME intersection |
| Inspect | Send a HOST_OP with a control envelope. The installed child admits `inspect` and `get` and binds identity on the server. Mutating calls return `capability.denied` before any approval |
| Close | Close the channel and wait for the child. Live mode opens `/dev/tty` independently and restores it on shutdown, including loss of the parent |

The application runs with restricted trust, shell execution disabled
and persistence off. A live child needs a controlling terminal.
Terminal output never belongs in a protocol frame. The host does not
accept an arbitrary stdin text pipe.

The [integration test](../../python/tests/test_native_host.py) is a compact
launcher and wire-format example. To check an installed build, point the
test at its executable. It runs the headless and live paths, then exits a
parent while keeping a copy of the IPC socket open. It compares terminal
attributes before and after each run and checks the actual scene text.

```sh
AVUI_HOST_BINARY="$PWD/build/prefix/bin/avui-host" python -m pytest -q python/tests/test_native_host.py -rs
```

The [Go host binding](../../bindings/go-host/) also uses the framed
protocol. Its [fault-injection helper](../../cpp/tests/host/host_child_main.cpp)
remains a separate test program with deliberate hang and crash modes.
Keep that helper out of production launch commands.

## What to read next

- `docs/reference/api-cpp.md` — the classified C++ surface the facade wraps
- `tests/acceptance/ac16_abi_bindings/` — the acceptance evidence
