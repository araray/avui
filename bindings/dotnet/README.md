# AVUI .NET binding (D1, AVUI-ABI-013)

Managed P/Invoke binding over the AVUI stable C ABI (`avui_c`, ABI major 1),
consuming only `cpp/include/avui/c/*.h` and the manifest
`cpp/abi/avui_c_abi.json`. No C++ internals cross the boundary.

## Layout

- `src/Avui` — the binding library (`net8.0`).
  - `Native/NativeMethods.cs` — exact P/Invoke signatures (Cdecl, matching
    `AVUI_C_CALL`; all strings pointer+length UTF-8, never `CharSet`).
  - `Native/NativeStructs.cs` — size-versioned struct projections; every
    struct sends its own `sizeof` in the leading `size` field (AVUI-ABI-006).
  - `Native/SafeHandles.cs` — `SafeHandle` ownership of the opaque handles;
    destroy is exactly-once, NULL-safe, finalizer-backed.
  - `Native/CallbackThunks.cs` — static native thunks rooted for the process
    lifetime; per-registration state is a `GCHandle` freed only after the
    matching unregister/destroy has returned (AVUI-ABI-005). Managed
    exceptions are contained at the boundary, never propagated.
- `AvuiRuntime` / `AvuiApp` / `AvuiSession` / `AvuiSubscription` — public
  wrappers with deterministic `Dispose` (child-before-parent: sessions, then
  apps, then the runtime).
- `AvuiException` — structured error projection (Schema 12.1): status, stable
  dotted code string, numeric FNV-1a code, category, retryable/fatal flags,
  optional context JSON, and the sanitized cause chain. Snapshots are
  deep-copied through `avui_error_copy`, so they survive later calls.
- `AvuiAbi` — packed version probing (`avui_abi_version`); every runtime
  creation checks the loaded library's ABI major first.
- `examples/HeadlessApp` — headless minimal app (no TTY required).
- `tests/Avui.Tests` — xunit suite covering version probing, UTF-8/embedded-NUL
  rules, structured errors, UI/calling thread dispatch, unregister lifetime,
  headless terminal acquisition, and deterministic dispose.

## Native library

`scripts/build-native.sh` stages `libavui_c.so` (+ shared `avui_core`,
`avui_config`) into `bindings/dotnet/.native` (git-ignored, `$ORIGIN` rpath).
The binding resolves the native library via, in order:

1. `AVUI_NATIVE_LIBRARY` (full path to the shared library),
2. `AVUI_NATIVE_DIR` (directory containing `libavui_c.so` / `avui_c.dll` /
   `libavui_c.dylib`),
3. the application base directory,
4. default platform probing.

## Build, test, run

```sh
bindings/dotnet/scripts/build-native.sh          # once (or after ABI changes)
cd bindings/dotnet
export AVUI_NATIVE_DIR="$PWD/.native"
dotnet test                                      # headless test suite
dotnet run --project examples/HeadlessApp        # headless example
```
