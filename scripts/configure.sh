#!/usr/bin/env bash
# Configure the AVUI/C++ build. Extra args are forwarded to cmake, e.g.:
#   scripts/configure.sh -DAVUI_ENABLE_MCP=ON
set -euo pipefail
cd "$(dirname "$0")/.."
cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug "$@"
