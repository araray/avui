#!/usr/bin/env bash
# Runs ONE of the five Node/TypeScript embedding examples by name and streams its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
#
# TypeScript runs natively via type stripping: plain `node file.ts`, no
# tsc, no package.json, zero npm dependencies. --no-warnings only
# silences the stderr "FFI is experimental" notice.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
name="${1:?usage: run_one.sh <example-name>}"

exec node --no-warnings "$HERE/examples/$name.ts"
