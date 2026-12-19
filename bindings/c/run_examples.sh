#!/usr/bin/env bash
# Build and run the five avui_c C embedding examples (bindings/c/examples)
# in order against the staged native library. Stops at the first failure
# with a clear stderr line; on success prints "all c examples passed".
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
NATIVE="$ROOT/bindings/.native"
BUILD="$ROOT/bindings/c/.build"
EXAMPLES=(01_boot_probe 02_event_bus 03_headless_terminal 04_contracts
          05_diagnostics)

mkdir -p "$BUILD"

# Stage libavui_c.so and its shared dependencies if needed (idempotent;
# blocks politely on the machine-wide compile-slot lock while busy).
bash "$ROOT/bindings/scripts/stage-native.sh" >&2

for name in "${EXAMPLES[@]}"; do
    rc=0
    gcc -std=c11 -Wall -Wextra -Werror -I "$ROOT/cpp/include" \
        "$ROOT/bindings/c/examples/$name.c" \
        -L"$NATIVE" -l:libavui_c.so -lstdc++ -lpthread \
        -Wl,-rpath,"$NATIVE" \
        -o "$BUILD/$name" || rc=$?
    if (( rc != 0 )); then
        echo "c example $name failed to build (exit $rc)" >&2
        exit "$rc"
    fi
done

for name in "${EXAMPLES[@]}"; do
    rc=0
    "$BUILD/$name" || rc=$?
    if (( rc != 0 )); then
        echo "c example $name failed with exit code $rc" >&2
        exit "$rc"
    fi
done

echo "all c examples passed"
