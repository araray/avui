#!/usr/bin/env bash
# Syncs the canonical avui_c public headers (cpp/include/avui/c/*.h) into the
# CAvui target's include tree. SwiftPM requires every target header to live
# inside the package directory, so the binding vendors verbatim copies of the
# canonical headers rather than hand-encoding ABI details.
#
#   scripts/sync-c-headers.sh          refresh the vendored copies
#   scripts/sync-c-headers.sh --check  fail if the vendored copies drift
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/../../.." && pwd)"
src="${repo_root}/cpp/include/avui/c"
dst="${script_dir}/../Sources/CAvui/include/avui/c"

if [[ "${1:-}" == "--check" ]]; then
    diff -r "${src}" "${dst}"
    exit 0
fi

mkdir -p "${dst}"
for header in avui_c.h error.h export.h runtime.h version.h; do
    cp "${src}/${header}" "${dst}/${header}"
done
