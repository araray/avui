#!/usr/bin/env bash
# Build a static libavui_c.a for the Rust binding tests/examples (B05-R1).
#
# The R1 card forbids editing native build files, and the canonical avui_c
# CMake target is I05/K1 wiring that does not exist yet, so this script
# replicates the standalone recipe of cpp/tests/abi/run_tests.sh: it compiles
# the in-tree C++ sources the facade wraps (all of cpp/src except the
# config/control subtrees, which need generated headers, and the ICU/Windows
# variants) together with the avui_c facade itself into one static archive.
#
# Output: bindings/rust/target/native/libavui_c.a (override with
# AVUI_RUST_NATIVE_DIR). The sys crate's build.rs picks it up automatically,
# or point AVUI_C_LIB_DIR at the directory.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
OUT="${AVUI_RUST_NATIVE_DIR:-$HERE/../target/native}"
mkdir -p "$OUT/obj"

# Use the shared stager's generated catalogs, or a local CMake build.
GEN_INCLUDE="${AVUI_GENERATED_INCLUDE:-}"
if [[ -z "$GEN_INCLUDE" ]]; then
    for candidate in "$ROOT/bindings/.native/build/cpp/generated" "$ROOT/build/cpp/generated"; do
        if [[ -f "$candidate/avui/i18n/i18n_artifacts.generated.hpp" ]]; then
            GEN_INCLUDE="$candidate"
            break
        fi
    done
fi
if [[ ! -f "$GEN_INCLUDE/avui/i18n/i18n_artifacts.generated.hpp" ||
      ! -f "$GEN_INCLUDE/avui/style/theme_catalog_artifacts.generated.hpp" ]]; then
    echo 'Missing generated catalogs. Run bindings/scripts/stage-native.sh or set AVUI_GENERATED_INCLUDE.' >&2
    exit 1
fi
# The archives must mangle identically to the CMake-built ones; on hosts
# with an older system nlohmann, prepend the newer tree (plain exported
# string because compile_one runs under xargs).
EXTRA_SYS=""
for dir in /home/linuxbrew/.linuxbrew/include; do
    [ -d "$dir/nlohmann" ] && EXTRA_SYS="-isystem $dir"
done
export GEN_INCLUDE EXTRA_SYS

compile_one() {
    src="$1"
    obj="$OUT/obj/$(echo "${src#cpp/src/}" | tr '/' '_').o"
    [ -f "$obj" ] && [ "$obj" -nt "$src" ] && return 0
    # shellcheck disable=SC2086 -- EXTRA_SYS contains compiler arguments.
    if ! g++ -std=c++17 -O1 -fPIC -fvisibility=hidden -fvisibility-inlines-hidden \
        -DAVUI_C_BUILDING_LIBRARY -I "$ROOT/cpp/include" -I "$ROOT/cpp/apps" \
        -I "$GEN_INCLUDE" $EXTRA_SYS -c "$ROOT/$src" -o "$obj"; then
        echo "build_native.sh: compilation failed for $src" >&2
        exit 1
    fi
}
export -f compile_one
export OUT ROOT

cd "$ROOT"
# AV-10: on any compile failure the old archive (if any) is left in place —
# the banner separates "sources failed to compile" from a missing archive.
find cpp/src -name '*.cpp' \
    | grep -v -e 'cpp/src/config/' -e 'cpp/src/control/' \
              -e unicode_impl_icu -e ucd_icu -e worker_process_windows \
    | xargs -P "${AVUI_ABI_JOBS:-4}" -n 1 bash -c 'compile_one "$0"' || {
        echo "build_native.sh: compilation failed, archive unchanged" >&2
        exit 1
    }

rm -f "$OUT/libavui_c.a"
ar rcs "$OUT/libavui_c.a" "$OUT"/obj/*.o
echo "built $OUT/libavui_c.a ($(find "$OUT/obj" -name '*.o' | wc -l) objects)"
