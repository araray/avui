#!/usr/bin/env bash
# clang-format check over AVUI's own C++ sources. Non-fatal if clang-format is absent.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v clang-format >/dev/null 2>&1; then
    echo "clang-format not found; skipping" >&2
    exit 0
fi
files=$(find cpp/include cpp/src cpp/tests -name '*.hpp' -o -name '*.cpp')
# shellcheck disable=SC2086
clang-format --dry-run --Werror $files
