#!/usr/bin/env bash
# Builds the C++ host test child (cpp/tests/host/host_child_main.cpp) plus
# the H1 host sources against prebuilt core archives, for the Go loopback
# tests. The child stands in for a real avui-host: it speaks exactly the
# frozen H1 wire protocol (Schema 4.1 framing + HOST_OP envelopes).
#
# Usage (from bindings/go-host):
#   ./scripts/build-host-child.sh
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
WORKDIR="${AVUI_BUILD_DIR:-$SRC/build-g2}"

mkdir -p "$WORKDIR/obj"
# The archives this script links were built by CMake against the homebrew
# nlohmann (3.12, string_view overloads); the system one mangles
# basic_json differently and fails at link time. Put brew first.
JSON_CFLAGS=""
[ -d /home/linuxbrew/.linuxbrew/include/nlohmann ] &&     JSON_CFLAGS="-isystem /home/linuxbrew/.linuxbrew/include"
JSON_CFLAGS="$JSON_CFLAGS $(pkg-config --cflags nlohmann_json 2>/dev/null || true)"
CXXFLAGS="-std=c++17 -I $SRC/cpp/include -I $LIBDIR/generated $JSON_CFLAGS -pthread"

for f in protocol server process_posix client; do
  g++ $CXXFLAGS -c "$SRC/cpp/src/host/$f.cpp" -o "$WORKDIR/obj/host_$f.o"
done
g++ $CXXFLAGS -c "$SRC/cpp/tests/host/host_child_main.cpp" -o "$WORKDIR/obj/host_child_main.o"
g++ -std=c++17 -pthread -o "$WORKDIR/avui-host-child" \
  "$WORKDIR/obj/host_child_main.o" \
  "$WORKDIR/obj/host_protocol.o" "$WORKDIR/obj/host_server.o" \
  "$WORKDIR/obj/host_process_posix.o" "$WORKDIR/obj/host_client.o" \
  "$LIBDIR/libavui_terminal.a" "$LIBDIR/libavui_adapters.a" \
  "$LIBDIR/libavui_config.a" "$LIBDIR/libavui_core.a"
echo "wrote $WORKDIR/avui-host-child"
