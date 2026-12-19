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

# i18n/messages.cpp needs the generated catalog header (B06); compile it
# with the generated include so the archive keeps the embedded-catalog
# symbols. Exported as a plain string because compile_one runs under xargs.
GEN_INCLUDE="${AVUI_GENERATED_INCLUDE:-}"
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
    extra=""
    case "$src" in
        cpp/src/config/*|cpp/src/control/*|cpp/src/i18n/*|cpp/src/style/*)
            [ -n "$GEN_INCLUDE" ] && extra="-I $GEN_INCLUDE" || return 0 ;;
    esac
    # shellcheck disable=SC2086 — $extra/$EXTRA_SYS are deliberately split
    g++ -std=c++17 -O1 -fPIC -fvisibility=hidden -fvisibility-inlines-hidden \
        -DAVUI_C_BUILDING_LIBRARY -I "$ROOT/cpp/include" $extra $EXTRA_SYS -c "$ROOT/$src" -o "$obj"
}
export -f compile_one
export OUT ROOT

cd "$ROOT"
find cpp/src -name '*.cpp' \
    | grep -v -e 'cpp/src/config/' -e 'cpp/src/control/' \
              -e unicode_impl_icu -e ucd_icu -e worker_process_windows \
    | xargs -P "${AVUI_ABI_JOBS:-4}" -n 1 bash -c 'compile_one "$0"'

rm -f "$OUT/libavui_c.a"
ar rcs "$OUT/libavui_c.a" "$OUT"/obj/*.o
echo "built $OUT/libavui_c.a ($(find "$OUT/obj" -name '*.o' | wc -l) objects)"
