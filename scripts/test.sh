#!/usr/bin/env bash
# Run all AVUI tests: C++ (ctest) and Python (pytest).
set -euo pipefail
cd "$(dirname "$0")/.."
ctest --test-dir build --output-on-failure
if command -v pytest >/dev/null 2>&1; then
    (cd python && python -m pytest -q)
else
    echo "pytest not found; skipping python tests" >&2
fi
