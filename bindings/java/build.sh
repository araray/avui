#!/usr/bin/env bash
# Compiles the Java binding machinery (src/Avui.java) and the five thin
# example mains (examples/*.java) into .build/ (gitignored scratch).
# Skips recompilation when a compiled stamp is newer than every source.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
BUILD="$HERE/.build"
STAMP="$BUILD/.compiled"

mkdir -p "$BUILD"
if [[ ! -f "$STAMP" || -n "$(find "$HERE/src" "$HERE/examples" -name '*.java' -newer "$STAMP" -print -quit)" ]]; then
    javac -d "$BUILD" "$HERE"/src/*.java "$HERE"/examples/*.java
    touch "$STAMP"
fi
