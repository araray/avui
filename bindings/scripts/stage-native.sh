#!/usr/bin/env bash
# Shared native staging for every avui_c language binding (the generalized
# recipe of bindings/dotnet/scripts/build-native.sh): builds the avui_c
# shared library plus its shared core/config dependencies from THIS worktree
# into a caller-chosen directory, with $ORIGIN rpath so the staged trio is
# self-contained. The C ABI sources are compiled here because the in-repo
# CMake wiring of the avui_c target belongs to packaging (K1); this script
# only consumes existing targets and headers.
#
# Usage: stage-native.sh [--clean] [OUT_DIR]
#   OUT_DIR defaults to bindings/.native (shared polyglot staging area).
#   Every successful run writes $OUT/staging.stamp (revision + UTC
#   moment) so callers can verify the staged trio's provenance (AV-09).
#
# Compile discipline: this host allows at most 4 concurrent compile jobs
# machine-wide, enforced as two flock slots x --parallel 2 (the same slot
# set /tmp/avui-build-slots that /tmp/avui_build4.sh uses, so a staged
# build and a repo build can never sum past the cap). The script blocks
# until a slot frees; blocking is normal. A per-output-tree lock serializes
# concurrent invocations so they never race on one build directory.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/bindings/.native"
if [[ "${1:-}" == "--clean" ]]; then
    rm -rf "$OUT"
    shift
fi
if [[ "${1:-}" != "" ]]; then
    OUT="$1"
fi
BUILD="$OUT/build"

mkdir -p "$OUT" "$BUILD"

exec 201>"$OUT/.lock"
flock 201

SLOTS=/tmp/avui-build-slots
mkdir -p "$SLOTS"
slot_fd=-1
for s in "$SLOTS"/slot.1 "$SLOTS"/slot.2; do
    exec 200>"$s"
    if flock -n 200; then
        slot_fd=200
        break
    fi
done
if (( slot_fd < 0 )); then
    echo "stage-native: both compile slots busy; waiting" >&2
    exec 200>"$SLOTS/slot.1"
    flock 200
    slot_fd=200
fi
trap "flock -u $slot_fd 2>/dev/null || true; flock -u 201 2>/dev/null || true" EXIT

if [[ ! -f "$BUILD/CMakeCache.txt" ]]; then
    cmake -S "$ROOT" -B "$BUILD" \
        -DAVUI_BUILD_SHARED=ON -DAVUI_BUILD_STATIC=OFF \
        -DAVUI_BUILD_TESTS=OFF -DAVUI_BUILD_EXAMPLES=OFF -DAVUI_BUILD_CLI=OFF \
        -DAVUI_BUILD_ANSI_VT=OFF -DAVUI_INSTALL=OFF -DCMAKE_BUILD_TYPE=Release
fi
# Always run the incremental core/config build: the C ABI wrapper below
# is recompiled against the CURRENT worktree headers on every staging
# run, so the shared pair it links must be brought up to date too —
# a wrapper newer than its core libraries is a version skew (ODR across
# DSOs) that crashes embedders. On an unchanged worktree this is a
# no-op dependency check, so per-run cost stays negligible.
cmake --build "$BUILD" --parallel 2 --target avui_core avui_config

# The worktree CMakeLists predates the E1/A1 source additions (packaging is
# K1's later task), so the C ABI facade and the runtime sources it wraps are
# compiled directly here against the shared core/config libraries. The link
# is confined to the manifest's C surface with a generated version script
# (the same AVUI-CPP-007 discipline as cpp/tests/abi/run_tests.sh), so the
# staged library exports pure C ABI symbols only.
python3 - "$BUILD" "$ROOT/cpp/abi/avui_c_abi.json" <<'PYEOF'
import json, sys
build = sys.argv[1]
manifest = json.load(open(sys.argv[2]))
names = sorted(f['name'] for f in manifest['functions'])
node = manifest['abi']['symbol_version_node']
with open(f'{build}/avui_c.map', 'w') as fh:
    fh.write(f'{node} {{\n  global:\n')
    for name in names:
        fh.write(f'    {name};\n')
    fh.write('  local: *;\n};\n')
PYEOF
g++ -std=c++17 -fPIC -shared -fvisibility=hidden -fvisibility-inlines-hidden \
    -DAVUI_C_BUILDING_LIBRARY \
    -I "$ROOT/cpp/include" -I "$BUILD/cpp/generated" \
    $(pkg-config --cflags nlohmann_json) \
    "$ROOT"/cpp/src/c/*.cpp \
    "$ROOT"/cpp/src/runtime/embedding.cpp \
    "$ROOT"/cpp/src/runtime/terminal_session.cpp \
    "$ROOT"/cpp/src/text/utf8.cpp \
    -L "$BUILD/cpp" -lavui_core -lavui_config \
    -Wl,--version-script="$BUILD/avui_c.map" \
    -Wl,-rpath,'$ORIGIN' -o "$OUT/libavui_c.so"

cp -u "$BUILD/cpp/libavui_core.so" "$BUILD/cpp/libavui_config.so" "$OUT/"

# Incremental compilation above includes uncommitted edits. The stamp
# records the checked-out revision and time for the example harness.
staged_rev="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || true)"
printf 'revision=%s\nstaged=%s\n' \
    "${staged_rev:-unknown}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$OUT/staging.stamp"
echo "staged: $OUT"
ls -l "$OUT"/*.so
