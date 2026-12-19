#!/usr/bin/env bash
# Stages the avui_c shared library trio (libavui_c.so + libavui_core.so +
# libavui_config.so, $ORIGIN rpath) for the .NET binding. The recipe lives in
# the shared polyglot staging script; this wrapper only pins the output
# directory. Usage: build-native.sh [--clean].
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
exec "$HERE/../../scripts/stage-native.sh" "$@" "$HERE/../.native"
