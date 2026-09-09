#!/usr/bin/env bash
# Stage the A1 C ABI facade and its native dependencies into .lib/ for the
# cgo link (see the #cgo LDFLAGS in cgo.go). Output is scratch only;
# bindings/go-cgo/.gitignore keeps it out of git.
#
# The facade (cpp/src/c) is compiled from this source tree together with the
# E1 runtime sources that are not yet part of any CMake target (embedding,
# terminal_session, executor, stdio). The core/config/terminal archives come
# from a native build directory:
#
#   AVUI_CORE_LIBDIR=/path/to/build/cpp ./scripts/build-cabi.sh
#
# Overrides: AVUI_ROOT (source tree, default: this repo), CXX.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG="$(cd "$HERE/.." && pwd)"
AVUI_ROOT="${AVUI_ROOT:-$(cd "$PKG/../.." && pwd)}"
CORE_LIBDIR="${AVUI_CORE_LIBDIR:-$AVUI_ROOT/build/cpp}"
CXX="${CXX:-g++}"
OUT="$PKG/.lib"

mkdir -p "$OUT"

JSON_CFLAGS="$(pkg-config --cflags nlohmann_json 2>/dev/null || true)"

SOURCES=(
    cpp/src/c/error.cpp
    cpp/src/c/runtime.cpp
    cpp/src/runtime/embedding.cpp
    cpp/src/runtime/terminal_session.cpp
    cpp/src/runtime/executor.cpp
    cpp/src/runtime/stdio.cpp
)

OBJS=()
for src in "${SOURCES[@]}"; do
    obj="$OUT/$(basename "${src%.cpp}").o"
    echo "CXX $src"
    # shellcheck disable=SC2086
    "$CXX" -std=c++17 -O2 -DAVUI_C_BUILDING_LIBRARY \
        -I "$AVUI_ROOT/cpp/include" $JSON_CFLAGS \
        -c "$AVUI_ROOT/$src" -o "$obj"
    OBJS+=("$obj")
done

echo "AR  libavui_cabi.a"
ar rcs "$OUT/libavui_cabi.a" "${OBJS[@]}"

for lib in avui_terminal avui_config avui_core; do
    cp "$CORE_LIBDIR/lib$lib.a" "$OUT/"
done

echo "staged: $OUT/libavui_cabi.a + core archives from $CORE_LIBDIR"
