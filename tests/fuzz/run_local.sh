#!/usr/bin/env bash
# Bounded local fuzz runs for B06 Q2 (no CI): C++ (ASan+UBSan harness
# linked against the B05 integration build) and Python (pure runner over
# the avui package). Every target runs against the committed seed corpus
# with a wall-clock budget; findings land under tests/fuzz/artifacts/
# (gitignored) and each target's exit code is reported.
#
# Environment:
#   AVUI_LIB_DIR    B05 static libs (default /av/data/swarm/avui/B05/int/build/cpp)
#   PY              Python interpreter (default /av/avalon/builds/pyenv/shims/python)
#   ITERATIONS      per-target iteration cap (default 3000)
#   TIME_BUDGET     per-target wall-clock budget in seconds (default 120)
#   TARGETS         space-separated subset of targets (default: all)
#
# Usage: run_local.sh
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
lib_dir="${AVUI_LIB_DIR:-/av/data/swarm/avui/B05/int/build/cpp}"
py="${PY:-/av/avalon/builds/pyenv/shims/python}"
iterations="${ITERATIONS:-3000}"
budget="${TIME_BUDGET:-120}"
artifacts="$here/artifacts"
mkdir -p "$artifacts"

cpp_targets="config-source data-parsers regex transforms text-unicode control-envelope capability-profile snapshot recording mcp-frame ahp-frame c-abi"
py_targets="config-source composition data-parsers regex transforms text-unicode redaction control-envelope capability-profile ahp-frame mcp-frame snapshot recording"
if [[ -n "${TARGETS:-}" ]]; then
    cpp_targets=$(comm -12 <(echo "$cpp_targets" | tr ' ' '\n' | sort) \
                           <(echo "$TARGETS" | tr ' ' '\n' | sort))
    py_targets=$(comm -12 <(echo "$py_targets" | tr ' ' '\n' | sort) \
                          <(echo "$TARGETS" | tr ' ' '\n' | sort))
fi

status=0
echo "== building C++ harness =="
AVUI_LIB_DIR="$lib_dir" "$here/cpp/build.sh" || exit 1

echo "== C++ targets =="
for target in $cpp_targets; do
    printf '%-20s ' "$target"
    "$here/cpp/build/avui_fuzz" "$target" "$here/seeds/$target" \
        --out "$artifacts" --iterations "$iterations" \
        --time-budget "$budget"
    rc=$?
    if [[ $rc -ne 0 ]]; then
        echo "  ^ finding: minimize with normalize_artifact.py --kind cpp"
        status=1
    fi
done

echo "== Python targets =="
for target in $py_targets; do
    printf '%-20s ' "$target"
    (cd "$repo" && PYTHONPATH="$repo/python" "$py" \
        "$here/python/pyfuzz.py" "$target" "$here/seeds/$target" \
        --out "$artifacts" --iterations "$iterations" \
        --time-budget "$budget")
    rc=$?
    if [[ $rc -ne 0 ]]; then
        echo "  ^ finding: minimize with normalize_artifact.py --kind python"
        status=1
    fi
done

if [[ $status -eq 0 ]]; then
    echo "all bounded runs clean"
else
    echo "findings recorded under $artifacts"
fi
exit $status
