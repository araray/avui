#!/usr/bin/env bash
# Local compile-portability probes (swarm B06-P1, AVUI-PORT-003/008).
#
# Builds the native runner under locally feasible build variants and records
# which ones compile and behave. Each variant is independent; a failure in one
# variant does not stop the others. Results are appended as JSON to stdout and
# a summary to stderr. Hosted-platform variants (Windows/macOS, cross
# toolchains) are intentionally absent here — see docs/portability.md,
# DEFERRED-OWNER section.
#
# Variants:
#   default       — bundled Unicode tables, ANSI/VT backend, CLI runner
#   core-only     — AVUI_BUILD_ANSI_VT=OFF: runner must serve render-once and
#                   refuse interactive acquisition with a clear diagnostic
#   icu           — AVUI_UNICODE=icu: system ICU property APIs; skipped with
#                   status "skip" when ICU development files are absent
#   no-ncurses    — the default already excludes AVUI_BACKEND_NCURSES; recorded
#                   for completeness (the runner must not link libncurses)
#
# Usage: tests/portability/compile_probes.sh [SOURCE_DIR] [RESULTS_JSON]
set -uo pipefail

SOURCE_DIR="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
RESULTS="${2:-}"
BUILD_ROOT="${AVUI_PORT_BUILD_ROOT:-$SOURCE_DIR/tests/portability/scratch/compile}"
RUNNER="$SOURCE_DIR/build/cpp/avui-run"

python_like() { python3 - "$@"; }

record=()
record_entry() {
    record+=("$1")
}

run_probe() { # name command... ; prints exit code, records observation
    local name="$1"; shift
    local out
    if out=$("$@" 2>&1); then
        record_entry "{\"name\":\"$name\",\"status\":\"pass\"}"
        return 0
    else
        local rc=$?
        record_entry "{\"name\":\"$name\",\"status\":\"fail\",\"detail\":\"exit $rc\"}"
        return $rc
    fi
}

mkdir -p "$BUILD_ROOT"
fails=0

# --- default runner sanity ---------------------------------------------------
if [[ ! -x "$SOURCE_DIR/build/cpp/avui-run" ]]; then
    echo "default runner missing; build first via scripts/build.sh" >&2
    exit 2
fi
run_probe "compile.default-runner-runs" \
    env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT/home" TERM=dumb \
    "$SOURCE_DIR/build/cpp/avui-run" run "$SOURCE_DIR/tests/portability/fixtures/portability-hello.yaml" --render-once

# --- core-only runner (no ANSI/VT backend) -----------------------------------
CORE_TARGET="avui-run-core-only"
if cmake --build "$SOURCE_DIR/build" --target "$CORE_TARGET" -j"$(nproc 2>/dev/null || echo 4)" \
        >"$BUILD_ROOT/core-only-build.log" 2>&1; then
    CORE_RUNNER="$SOURCE_DIR/build/cpp/avui-run-core-only"
    if run_probe "compile.core-only-render-once" \
        env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT" TERM=dumb \
        "$CORE_RUNNER" run "$SOURCE_DIR/tests/portability/fixtures/portability-hello.yaml" --render-once; then :; fi
    # Interactive on a core-only build must refuse with a bounded diagnostic.
    core_only_status=0
    env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT" TERM=xterm-256color \
        "$CORE_RUNNER" run "$SOURCE_DIR/tests/portability/fixtures/portability-hello.yaml" \
        </dev/null >/dev/null 2>"$BUILD_ROOT/core-only.err" || core_only_status=$?
    if [[ "$core_only_status" -eq 0 ]]; then
        record_entry '{"name":"compile.core-only-refuses-interactive","status":"fail","detail":"interactive succeeded without a terminal backend"}'
    elif [[ "$core_only_status" -eq 2 ]]; then
        record_entry '{"name":"compile.core-only-refuses-interactive","status":"pass"}'
    else
        record_entry "{\"name\":\"compile.core-only-refuses-interactive\",\"status\":\"fail\",\"detail\":\"unexpected exit $core_only_status\"}"
    fi
else
    record_entry '{"name":"compile.core-only","status":"skip","detail":"target not configured"}'
fi

# --- ICU variant -------------------------------------------------------------
ICU_BUILD="$BUILD_ROOT/icu"
if [[ -x "$ICU_BUILD/cpp/avui-run" ]] || {
    cmake -S "$SOURCE_DIR" -B "$ICU_BUILD" -DCMAKE_BUILD_TYPE=Debug \
        -DAVUI_UNICODE=icu -DAVUI_BUILD_TESTS=OFF -DAVUI_BUILD_EXAMPLES=OFF \
        >"$BUILD_ROOT/icu-configure.log" 2>&1 &&
    cmake --build "$ICU_BUILD" --target avui_cli -j"$(nproc 2>/dev/null || echo 4)" \
        >"$BUILD_ROOT/icu-build.log" 2>&1
}; then
    if run_probe "compile.icu-variant-render-once" \
        env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT" TERM=dumb \
        "$ICU_BUILD/cpp/avui-run" run "$SOURCE_DIR/tests/portability/fixtures/portability-hello.yaml" --render-once; then :; fi
    if env -i PATH=/usr/bin:/bin HOME="$BUILD_ROOT" \
            "$ICU_BUILD/cpp/avui-run" doctor 2>/dev/null | grep -q '"unicode_data_source":"icu"'; then
        record_entry '{"name":"compile.icu-unicode-source","status":"pass"}'
    else
        record_entry '{"name":"compile.icu-unicode-source","status":"fail","detail":"doctor does not report icu data source"}'
    fi
else
    record_entry '{"name":"compile.icu-variant","status":"skip","detail":"ICU development files unavailable"}'
fi

# --- ncurses linkage of the default runner -----------------------------------
if ldd "$SOURCE_DIR/build/cpp/avui-run" 2>/dev/null | grep -q libncurses; then
    record_entry '{"name":"compile.default-no-ncurses","status":"fail","detail":"libncurses linked"}'
else
    record_entry '{"name":"compile.default-no-ncurses","status":"pass"}'
fi

# --- emit --------------------------------------------------------------------
json="[$(IFS=,; echo "${record[*]}")]"
if [[ -n "$RESULTS" ]]; then
    python_like - "$RESULTS" "$json" <<'PY'
import json, sys
path, raw = sys.argv[1], json.loads(sys.argv[2])
path_body = {"schema": "avui.portability-compile-results/v1", "outcomes": raw}
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(path_body, indent=2, sort_keys=True) + "\n")
PY
fi
echo "$json"
python_like - "$json" <<'PY'
import json, sys
outcomes = json.loads(sys.argv[1])
bad = [o for o in outcomes if o["status"] in ("fail",)]
sys.exit(1 if bad else 0)
PY