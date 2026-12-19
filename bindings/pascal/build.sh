#!/usr/bin/env bash
# Builds the avui_c Free Pascal binding unit and the embedding examples.
# Usage: build.sh [example-name]   (no argument = all five examples)
# Artifacts (binaries, .ppu, .o) land in bindings/pascal/.build only.
# fpc is a single-process compiler, so every invocation is one job.
#
# Link flags: the unit's `external 'avui_c'` clauses make ld search for
# libavui_c.so; -Fl (lowercase L; -FL is the dynamic-linker selector,
# a different option) adds the staged bindings/.native directory to the
# linker's library path. libavui_c.so carries its own DT_NEEDED chain
# (libavui_core.so via an $ORIGIN runpath, libstdc++/libgcc/libc from the
# system), so no extra C runtime link flags are needed.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
NATIVE="$ROOT/bindings/.native"
BUILD="$HERE/.build"

mkdir -p "$BUILD"

FPC_FLAGS=(-B -FE"$BUILD" -FU"$BUILD" -Fu"$HERE" -Fu"$BUILD" -Fl"$NATIVE")

# Unit first, then the programs (each program links libavui_c.so via -Fl).
fpc "${FPC_FLAGS[@]}" "$HERE/avui_c.pas"

if [ $# -ge 1 ]; then
    names=("$1")
else
    names=(01_boot_probe 02_event_bus 03_headless_terminal 04_contracts
           05_diagnostics)
fi

for name in "${names[@]}"; do
    fpc "${FPC_FLAGS[@]}" "$HERE/examples/$name.pas"
done
