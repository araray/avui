# AVUI Rust bindings (B05-R1, AVUI-ABI-011)

Rust bindings over the canonical versioned C ABI (`avui_c`,
`cpp/include/avui/c/*.h`; symbol manifest `cpp/abi/avui_c_abi.json`).

- `avui-sys/` — raw FFI crate. `src/abi.rs` is generated from the manifest by
  `generate.py` (`python3 avui-sys/generate.py` after a manifest change); the
  generated file is committed, so building needs no Python.
- `avui/` — safe crate: RAII handles, borrow-enforced child-before-parent
  teardown, `Send`/`Sync` mirroring the C threading contract, callback
  trampolines with panic containment, owned structured errors
  (Schema 12.1), pointer+length UTF-8 strings (embedded NULs preserved,
  invalid UTF-8 rejected), ABI version/feature probing.
- `avui/examples/headless.rs` — minimal headless app: runtime, event
  subscription, headless terminal acquisition, drain, teardown.

## Building and testing

The canonical `avui_c` CMake target is I05/K1 wiring that does not exist
yet, so the native archive is built out of tree sources by:

```sh
bindings/rust/scripts/build_native.sh   # -> bindings/rust/target/native/libavui_c.a
```

It compiles the facade (`cpp/src/c`) plus the in-tree C++ sources it wraps
(excluding `cpp/src/config` and `cpp/src/control`, which need generated
headers, and the ICU/Windows variants), mirroring the standalone recipe of
`cpp/tests/abi/run_tests.sh`. The sys crate's `build.rs` links
`target/native/libavui_c.a` automatically; override with `AVUI_C_LIB_DIR`
to consume a staged/installed `libavui_c.a` instead (then the archive's own
dependency chain — core/config/terminal — must be linked by the consumer).

```sh
cd bindings/rust
cargo test                          # ABI conformance + safe-wrapper tests
cargo run -p avui --example headless
```

`target/` (including the native archive) is gitignored.
