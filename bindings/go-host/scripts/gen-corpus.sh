#!/usr/bin/env bash
# Builds and runs the C++ corpus generator for the pure-Go host client.
# The generator encodes the frozen H1 wire artifacts with the reference C++
# implementation; the Go tests then prove byte parity against them.
#
# Usage (from bindings/go-host):
#   ./scripts/gen-corpus.sh
#
# Environment:
#   AVUI_SRC      path to the repo root          (default: ../..)
#   AVUI_LIBDIR   path to prebuilt core archives (default: $AVUI_SRC/build/cpp)
#                 The archives must be built from the same commit as the
#                 checked-out sources (e.g. the B05 integration build).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${AVUI_SRC:-$(cd "$HERE/../../.." && pwd)}"
LIBDIR="${AVUI_LIBDIR:-$SRC/build/cpp}"
OUT="${AVUI_CORPUS_OUT:-$HERE/../testdata/corpus/wire.json}"
WORKDIR="${AVUI_BUILD_DIR:-$SRC/build-g2}"

mkdir -p "$WORKDIR/obj" "$(dirname "$OUT")"
JSON_CFLAGS="$(pkg-config --cflags nlohmann_json)"
CXXFLAGS="-std=c++17 -I $SRC/cpp/include -I $LIBDIR/generated $JSON_CFLAGS -pthread"

g++ $CXXFLAGS -c "$SRC/cpp/src/host/protocol.cpp" -o "$WORKDIR/obj/gencorpus_protocol.o"
g++ $CXXFLAGS -c "$HERE/../internal/gencorpus/main.cpp" -o "$WORKDIR/obj/gencorpus_main.o"
g++ -std=c++17 -pthread -o "$WORKDIR/avui-gencorpus" \
  "$WORKDIR/obj/gencorpus_main.o" "$WORKDIR/obj/gencorpus_protocol.o" \
  "$LIBDIR/libavui_terminal.a" "$LIBDIR/libavui_adapters.a" \
  "$LIBDIR/libavui_config.a" "$LIBDIR/libavui_core.a"

"$WORKDIR/avui-gencorpus" "$OUT"
echo "wrote $OUT"
