#!/usr/bin/env bash
# Runs ONE of the five Rust embedding examples by name and streams its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
name="${1:?usage: run_one.sh <example-name>}"

cd "$HERE"
if [[ -n "${AVUI_C_SHARED_DIR:-}" ]]; then
    export LD_LIBRARY_PATH="$AVUI_C_SHARED_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
exec cargo run --example "$name" --quiet -j 2
