#!/usr/bin/env bash
# Runs ONE of the five Free Pascal embedding examples by name and streams
# its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
#
# fpc-linked binaries carry no rpath entry for libavui_c.so, so the
# staged directory goes on the loader path through LD_LIBRARY_PATH. The
# rebuild (compiler chatter only) is diverted to stderr so stdout stays
# byte-comparable against the fixtures.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
NATIVE="$ROOT/bindings/.native"
name="${1:?usage: run_one.sh <example-name>}"

export LD_LIBRARY_PATH="$NATIVE${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

bash "$HERE/build.sh" "$name" 1>&2
exec "$HERE/.build/$name"
