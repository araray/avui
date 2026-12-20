#!/usr/bin/env bash
# Runs ONE of the Go embedding examples by name and streams its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
#
# Builds first and then execs the binary (build-then-run is much faster
# than `go run`, which re-links every invocation). Parallelism is capped
# at 2 (-p 2) per the host build rules. The staged shared libraries in
# bindings/.native are already built; nothing else is compiled here.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
name="${1:?usage: run_one.sh <example-name>}"

cd "$HERE"

# Some version managers parse diagnostics together with the path. Ask
# under the portable C locale, then use the selected binary directly.
if ! root="$(LC_ALL=C go env GOROOT)" || [[ -z "$root" || "$root" == *$'\n'* || ! -x "$root/bin/go" ]]; then
    echo 'go-cgo: go env GOROOT did not return one valid toolchain path' >&2
    exit 1
fi
export GOROOT="$root"
"$root/bin/go" version >/dev/null

mkdir -p ".build"
"$root/bin/go" build -p 2 -o ".build/$name" "./examples/$name"
exec "$HERE/.build/$name"
