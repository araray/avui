#!/usr/bin/env bash
# Runs ONE of the five C embedding examples by name and streams its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
name="${1:?usage: run_one.sh <example-name>}"

if [[ "${AVUI_EXAMPLES_PRESTAGED:-0}" != 1 ]]; then
    bash "$ROOT/bindings/scripts/stage-native.sh" >/dev/null
fi

mkdir -p "$HERE/.build"
gcc -std=c11 -Wall -Wextra -Werror -I "$ROOT/cpp/include" \
    -c "$HERE/examples/$name.c" -o "$HERE/.build/$name.o"
gcc -o "$HERE/.build/$name" "$HERE/.build/$name.o" \
    -L"$ROOT/bindings/.native" -l:libavui_c.so -lstdc++ -lpthread \
    -Wl,-rpath,"$ROOT/bindings/.native"
exec "$HERE/.build/$name"
