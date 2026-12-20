// Link-time discovery of the avui_c static archive.
//
// The canonical avui_c CMake target is I05/K1 wiring that does not exist yet,
// so for now the archive is produced out-of-band by
// bindings/rust/scripts/build_native.sh (the recipe mirrors
// cpp/tests/abi/run_tests.sh). Resolution order:
//   1. $AVUI_C_LIB_DIR/libavui_c.a
//   2. <workspace>/target/native/libavui_c.a (build_native.sh default output)
// Without an archive the crate still compiles; only final binary links fail.
use std::env;
use std::path::PathBuf;

fn main() {
    println!("cargo:rerun-if-env-changed=AVUI_C_LIB_DIR");

    // The polyglot fixture shares the same staged Linux facade as the
    // other examples. Keep static linking as the default for consumers.
    println!("cargo:rerun-if-env-changed=AVUI_C_SHARED_DIR");
    if let Some(dir) = env::var_os("AVUI_C_SHARED_DIR").map(PathBuf::from) {
        let library = dir.join("libavui_c.so");
        assert!(library.is_file(), "missing staged {}", library.display());
        println!("cargo:rerun-if-changed={}", library.display());
        println!("cargo:rustc-link-search=native={}", dir.display());
        println!("cargo:rustc-link-lib=dylib=avui_c");
        return;
    }

    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let default_dir = manifest_dir.join("../target/native");

    let dir = env::var("AVUI_C_LIB_DIR")
        .map(PathBuf::from)
        .ok()
        .filter(|d| d.join("libavui_c.a").exists())
        .or_else(|| default_dir.join("libavui_c.a").exists().then_some(default_dir));

    match dir {
        Some(d) => {
            println!("cargo:rerun-if-changed={}", d.join("libavui_c.a").display());
            println!("cargo:rustc-link-search=native={}", d.display());
            println!("cargo:rustc-link-lib=static=avui_c");
            let os = env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
            match os.as_str() {
                "macos" => println!("cargo:rustc-link-lib=dylib=c++"),
                "linux" | "freebsd" | "openbsd" | "netbsd" => {
                    println!("cargo:rustc-link-lib=dylib=stdc++");
                    println!("cargo:rustc-link-lib=dylib=pthread");
                }
                _ => {}
            }
        }
        None => println!(
            "cargo:warning=libavui_c.a not found; run bindings/rust/scripts/build_native.sh \
             or set AVUI_C_LIB_DIR"
        ),
    }
}
