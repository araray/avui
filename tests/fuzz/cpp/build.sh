#!/usr/bin/env bash
# Build the B06 Q2 C++ fuzz harness with the system g++.
#
# g++ has no libFuzzer runtime, so the harness is the deterministic
# seeded-loop driver in fuzz_harness.cpp, compiled with ASan+UBSan and
# linked against the local build and headers.
#
# Environment:
#   AVUI_LIB_DIR   static libs dir (default build/cpp under the repository root)
#   AVUI_ASAN      1 (default) to build with ASan+UBSan; 0 to skip sanitizers
#                  (adds a 2 GiB address-space rlimit to the harness run)
#
# Usage: build.sh [output-path]

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
lib_dir="${AVUI_LIB_DIR:-$repo/build/cpp}"
out="${1:-$here/build/avui_fuzz}"

flags=(-std=c++17 -O1 -g -fno-omit-frame-pointer -Wall -Wextra)
if [[ "${AVUI_ASAN:-1}" == "1" ]]; then
    flags+=(-fsanitize=address,undefined -fno-sanitize-recover=all)
fi

mkdir -p "$(dirname "$out")"
# The B05 libs were compiled against the brew nlohmann 3.12.0 (which carries
# the json_abi_v3_12_0 inline namespace); keep its headers ahead of the
# system copy so the ABI namespace matches.
/usr/bin/g++ "${flags[@]}" \
    -I /home/linuxbrew/.linuxbrew/include \
    -I "$here/../../../cpp/include" \
    -o "$out" \
    "$here/fuzz_harness.cpp" \
    -L "$lib_dir" \
    -lavui_config -lavui_terminal -lavui_c -lavui_adapters -lavui_core \
    -lyaml-cpp -ldl -lcurses -lform \
    -Wl,-rpath,/usr/lib/x86_64-linux-gnu

echo "built: $out"
