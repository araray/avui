#!/usr/bin/env bash
# Builds the avui_c shared library (plus its shared core/config dependencies)
# from THIS worktree into bindings/dotnet/.native, with $ORIGIN rpath so the
# staged trio is self-contained. The C ABI sources are compiled here because
# the in-repo CMake wiring of the avui_c target belongs to packaging (K1);
# this script only consumes existing targets and headers.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
OUT="$ROOT/bindings/dotnet/.native"
BUILD="$OUT/build"

if [[ "${1:-}" == "--clean" ]]; then
    rm -rf "$OUT"
fi

mkdir -p "$OUT" "$BUILD"

if [[ ! -f "$BUILD/cpp/libavui_core.so" ]]; then
    cmake -S "$ROOT" -B "$BUILD" \
        -DAVUI_BUILD_SHARED=ON -DAVUI_BUILD_STATIC=OFF \
        -DAVUI_BUILD_TESTS=OFF -DAVUI_BUILD_EXAMPLES=OFF -DAVUI_BUILD_CLI=OFF \
        -DAVUI_BUILD_ANSI_VT=OFF -DAVUI_INSTALL=OFF -DCMAKE_BUILD_TYPE=Release
    cmake --build "$BUILD" -j"$(nproc)" --target avui_core avui_config
fi

# The worktree CMakeLists predates the E1/A1 source additions (packaging is
# K1's later task), so the C ABI facade and the runtime sources it wraps are
# compiled directly here against the shared core/config libraries.
g++ -std=c++17 -fPIC -shared -DAVUI_C_BUILDING_LIBRARY \
    -I "$ROOT/cpp/include" -I "$BUILD/cpp/generated" \
    $(pkg-config --cflags nlohmann_json) \
    "$ROOT"/cpp/src/c/*.cpp \
    "$ROOT"/cpp/src/runtime/embedding.cpp \
    "$ROOT"/cpp/src/runtime/terminal_session.cpp \
    "$ROOT"/cpp/src/text/utf8.cpp \
    -L "$BUILD/cpp" -lavui_core -lavui_config \
    -Wl,-rpath,'$ORIGIN' -o "$OUT/libavui_c.so"

cp -u "$BUILD/cpp/libavui_core.so" "$BUILD/cpp/libavui_config.so" "$OUT/"
echo "staged: $OUT"
ls -l "$OUT"/*.so
