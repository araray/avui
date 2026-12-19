#!/usr/bin/env bash
# Runs ONE of the five Java embedding examples by name and streams its stdout.
# Usage: run_one.sh <example-name>   (e.g. 01_boot_probe)
# Contract shared with every polyglot binding dir: exit 0 = the example
# passed its checks; stdout = exactly the example's own output.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
name="${1:?usage: run_one.sh <example-name>}"

case "$name" in
    01_boot_probe) main=BootProbe ;;
    02_event_bus) main=EventBus ;;
    03_headless_terminal) main=HeadlessTerminal ;;
    04_contracts) main=Contracts ;;
    05_diagnostics) main=Diagnostics ;;
    BootProbe|EventBus|HeadlessTerminal|Contracts|Diagnostics) main="$name" ;;
    *)
        echo "unknown example: $name" >&2
        exit 2
        ;;
esac

bash "$HERE/build.sh"

exec java --enable-native-access=ALL-UNNAMED \
    -Dstdout.encoding=UTF-8 -Dstderr.encoding=UTF-8 \
    -Davui.native="$ROOT/bindings/.native/libavui_c.so" \
    -cp "$HERE/.build" "$main"
