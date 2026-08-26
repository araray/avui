#!/usr/bin/env bash
# Build the AVUI/C++ tree (configure first via scripts/configure.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
cmake --build build -j "$(nproc 2>/dev/null || echo 4)"
