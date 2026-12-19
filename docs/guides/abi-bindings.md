# C ABI and language bindings

The stable C facade and the four first-party bindings. Names are frozen
by ADR-0005; the ABI's authority is the manifest
(`cpp/abi/avui_c_abi.json`) and the acceptance corpus
(`cpp/tests/abi/run_tests.sh`), which the AC-16 pack drives end-to-end.

## The C ABI (`avui_c`)

- `include/avui/c/avui_c.h` — the single public facade; the version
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

## Rust (`bindings/rust`)

`cargo build` in `bindings/rust` after
`AVUI_GENERATED_INCLUDE=<build>/cpp/generated bash scripts/build_native.sh`
stages `target/native/libavui_c.a`; `cargo test` then runs the binding
suite (verified on aarch64 by the AC-16 pack; the local rustup proxy is
broken by the host's exec wrapper, recorded honestly).

## Go

- `bindings/go` — cgo binding against the same archive.
- `bindings/go-host` — the pure-Go host client speaking the framed IPC
  protocol to an out-of-process `avui-host` child; build the child with
  `scripts/build-host-child.sh` (needs `AVUI_LIBDIR` pointing at a built
  archive tree). Host loss — crash, SIGKILL, protocol violation, hang —
  is detected and reaped (AC-16 host-loss matrix).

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

`avui-host` (B05-H1) serves embedded surfaces over the bounded IPC
envelope with handshake, capability negotiation, and loss detection.
Enable adapters (`AVUI_BUILD_ADAPTERS=ON`) to build it alongside the
protocol stacks.

## What to read next

- `docs/reference/api-cpp.md` — the classified C++ surface the facade wraps
- `tests/acceptance/ac16_abi_bindings/` — the acceptance evidence
