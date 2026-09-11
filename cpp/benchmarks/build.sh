#!/usr/bin/env bash
# Build the local AVUI/C++ benchmark binary with the plain toolchain the
# benchmark contract requires (g++ -std=c++17 -O2).
#
# Default links against the read-only B05 integration build tree; pass
# AVUI_BENCH_BUILD=<path to a build dir containing cpp/libavui_*.a> and
# AVUI_BENCH_INCLUDE=<path to cpp/include> to override.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
build="${AVUI_BENCH_BUILD:-/av/data/swarm/avui/B05/int/build}"
include="${AVUI_BENCH_INCLUDE:-$repo/cpp/include}"
out="${1:-$repo/build-bench/avui_bench}"

mkdir -p "$(dirname "$out")"
g++ -std=c++17 -O2 -I"$include" -o "$out" \
    "$repo/cpp/benchmarks/avui_bench.cpp" \
    -L"$build/cpp" \
    -lavui_c -lavui_core -lavui_config -lavui_terminal -lyaml-cpp \
    -Wl,-rpath,"$build/cpp"
echo "built $out"
