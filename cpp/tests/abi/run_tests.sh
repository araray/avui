#!/usr/bin/env bash
# Focused avui_c ABI acceptance runner (B05-A1; AVUI-ABI-001…010, CPP-007).
# Standalone (no cmake): compiles the facade plus the in-tree C++ sources it
# wraps, links a test shared library, and runs:
#   1. the gtest conformance suite (cpp/tests/abi/test_abi.cpp)
#   2. the pure-C consumer (gcc -std=c11; cpp/tests/abi/test_consumer.c)
#   3. the dynamic symbol audit (AVUI-CPP-007): a version script generated
#      from cpp/abi/avui_c_abi.json must yield exactly the manifest's symbols
#   4. manifest determinism and additive-evolution/dual-major simulation
#      (scripts/generate_c_abi_manifest.py --check / --check-additive)
#
# Requirements: g++ (C++17), gcc (C11), python3, gtest, and a yaml-cpp
# runtime library (pulled in only because this harness compiles all of
# cpp/src; the CMake target will link avui_core/avui_config properly).
# Set AVUI_GENERATED_INCLUDE to the directory holding the generated headers
# (control_artifacts.generated.hpp, config_artifacts.generated.hpp) — e.g.
# a build tree's cpp/generated. AVUI_ABI_BUILD_DIR overrides the object dir.
set -euo pipefail
cd "$(dirname "$0")" && REPO_ROOT="$(cd ../../.. && pwd)"
cd "$REPO_ROOT"
ROOT="$(pwd)"
BUILD="${AVUI_ABI_BUILD_DIR:-$ROOT/cpp/tests/abi/.build}"
GEN_INCLUDE="${AVUI_GENERATED_INCLUDE:-}"
mkdir -p "$BUILD/obj"

YAML_LIB=""
# ldconfig knows the platform's multiarch location (aarch64, x86_64, ...);
# the hardcoded paths cover hosts where ldconfig output is unusable.
_LDCONFIG=$(command -v ldconfig || echo /sbin/ldconfig)
for candidate in $("$_LDCONFIG" -p 2>/dev/null | awk '/libyaml-cpp[.]so/ {print $NF}' | sort -u) \
    /lib/x86_64-linux-gnu/libyaml-cpp.so.0.7 \
    /usr/lib/x86_64-linux-gnu/libyaml-cpp.so /usr/lib/libyaml-cpp.so; do
    if [ -e "$candidate" ]; then YAML_LIB="$candidate"; break; fi
done
YAML_DIR=""
[ -n "$YAML_LIB" ] && YAML_DIR="$(dirname "$YAML_LIB")"
RPATH_LINK=()
[ -n "$YAML_DIR" ] && RPATH_LINK=(-Wl,-rpath-link,"$YAML_DIR")

# The standalone compile needs the same nlohmann (>= 3.12, string_view
# operator[]) the CMake builds resolve; prefer the homebrew tree when the
# system one is older. AVUI_ABI_EXTRA_INCLUDES adds more -isystem dirs.
# compile_one runs under `xargs bash -c`, so this must be a plain
# exported string — bash arrays do not survive the boundary.
EXTRA_SYS=""
_extra="${AVUI_ABI_EXTRA_INCLUDES:-}"
for dir in /home/linuxbrew/.linuxbrew/include ${_extra//:/ }; do
    [ -n "$dir" ] && [ -d "$dir/nlohmann" ] && EXTRA_SYS="$EXTRA_SYS -isystem $dir"
done
export EXTRA_SYS

compile_one() {
    src="$1"
    obj="$BUILD/obj/$(echo "$src" | tr '/' '_').o"
    [ -f "$obj" ] && [ "$obj" -nt "$src" ] && return 0
    extra=()
    case "$src" in
        cpp/src/config/*|cpp/src/control/*|cpp/src/i18n/*|cpp/src/style/*)
            [ -n "$GEN_INCLUDE" ] && extra+=(-I "$GEN_INCLUDE") || return 0 ;;
    esac
    # shellcheck disable=SC2086 — EXTRA_SYS is deliberately word-split
    g++ -std=c++17 -O1 -fPIC -fvisibility=hidden -fvisibility-inlines-hidden \
        -I cpp/include "${extra[@]}" $EXTRA_SYS -c "$src" -o "$obj"
}
export -f compile_one
export BUILD GEN_INCLUDE

find cpp/src -name '*.cpp' \
    | grep -v -e unicode_impl_icu -e ucd_icu -e worker_process_windows \
    | xargs -P "${AVUI_ABI_JOBS:-4}" -n 1 bash -c 'compile_one "$0"' 

echo "== link libavui_c_test.so"
g++ -shared -fvisibility=hidden -o "$BUILD/libavui_c_test.so" \
    "$BUILD"/obj/*.o -lpthread $YAML_LIB

echo "== symbol audit (AVUI-CPP-007)"
python3 - "$BUILD" <<'PYEOF'
import json, subprocess, sys
build = sys.argv[1]
manifest = json.load(open('cpp/abi/avui_c_abi.json'))
names = sorted(f['name'] for f in manifest['functions'])
node = manifest['abi']['symbol_version_node']
with open(f'{build}/avui_c.map', 'w') as fh:
    fh.write(f'{node} {{\n  global:\n')
    for name in names:
        fh.write(f'    {name};\n')
    fh.write('  local: *;\n};\n')
PYEOF
g++ -shared -fvisibility=hidden -Wl,--version-script="$BUILD/avui_c.map" \
    -o "$BUILD/libavui_c_vs.so" "$BUILD"/obj/*.o -lpthread $YAML_LIB
python3 - "$BUILD" <<'PYEOF'
import json, subprocess, sys
build = sys.argv[1]
manifest = json.load(open('cpp/abi/avui_c_abi.json'))
expected = sorted(f['name'] for f in manifest['functions'])
node = manifest['abi']['symbol_version_node']
out = subprocess.run(['nm', '-D', '--defined-only', f'{build}/libavui_c_vs.so'],
                     capture_output=True, text=True, check=True).stdout
actual = sorted({line.split()[-1].split('@')[0] for line in out.splitlines()
                 if line.split() and line.split()[-1].split('@')[0] != node})
if actual != expected:
    print('symbol audit FAILED', file=sys.stderr)
    print('missing:', sorted(set(expected) - set(actual)), file=sys.stderr)
    print('extra:', sorted(set(actual) - set(expected)), file=sys.stderr)
    sys.exit(1)
print(f'symbol audit OK: {len(actual)} symbols under {node}, no C++ exports')
PYEOF

echo "== manifest determinism and additive/dual-major simulation"
python3 scripts/generate_c_abi_manifest.py --check
python3 - <<'PYEOF'
import json, subprocess, sys
base = json.loads(subprocess.run(
    ['python3', 'scripts/generate_c_abi_manifest.py', '--stdout'],
    capture_output=True, text=True, check=True).stdout)
again = json.loads(subprocess.run(
    ['python3', 'scripts/generate_c_abi_manifest.py', '--stdout'],
    capture_output=True, text=True, check=True).stdout)
assert base == again, 'manifest generation is not deterministic'
json.dump(base, open('/tmp/avui_abi_v1.json', 'w'))
minor = json.loads(json.dumps(base))
minor['abi']['minor'] += 1
minor['abi']['packed'] = (minor['abi']['major'] << 16) | minor['abi']['minor']
minor['functions'].append({'header': 'avui/c/runtime.h',
                           'name': 'avui_runtime_stats',
                           'params': [{'name': 'rt', 'type': 'avui_runtime_h'}],
                           'returns': 'avui_status'})
minor['structs']['avui_error_t']['fields'].append(
    {'name': 'trace_id', 'type': 'const char*'})
json.dump(minor, open('/tmp/avui_abi_v1_1.json', 'w'))
breaking = json.loads(json.dumps(minor))
breaking['abi']['major'] += 1
breaking['functions'] = [f for f in breaking['functions']
                         if f['name'] != 'avui_alloc']
json.dump(breaking, open('/tmp/avui_abi_v2.json', 'w'))
ok = subprocess.run(['python3', 'scripts/generate_c_abi_manifest.py',
                     '--check-additive', '/tmp/avui_abi_v1.json',
                     '/tmp/avui_abi_v1_1.json'],
                    capture_output=True).returncode == 0
bad = subprocess.run(['python3', 'scripts/generate_c_abi_manifest.py',
                      '--check-additive', '/tmp/avui_abi_v1.json',
                      '/tmp/avui_abi_v2.json'],
                     capture_output=True).returncode != 0
if not (ok and bad):
    print('additive/dual-major simulation FAILED', file=sys.stderr)
    sys.exit(1)
print('manifest determinism and additive/dual-major simulation OK')
PYEOF

echo "== gtest conformance suite"
# shellcheck disable=SC2086 — EXTRA_SYS is deliberately word-split
g++ -std=c++17 -O1 -Wall -Wextra -Wno-mismatched-new-delete -I cpp/include $EXTRA_SYS \
    -c cpp/tests/abi/test_abi.cpp -o "$BUILD/test_abi.o"
g++ -o "$BUILD/test_abi" "$BUILD/test_abi.o" -L"$BUILD" -l:libavui_c_test.so \
    -lgtest -lgtest_main -lpthread -Wl,-rpath,"$BUILD" "${RPATH_LINK[@]}"
"$BUILD/test_abi"

echo "== pure-C consumer (gcc -std=c11)"
gcc -std=c11 -Wall -Wextra -Werror -I cpp/include \
    -c cpp/tests/abi/test_consumer.c -o "$BUILD/test_consumer.o"
gcc -o "$BUILD/test_consumer" "$BUILD/test_consumer.o" -L"$BUILD" \
    -l:libavui_c_test.so -lstdc++ -lpthread -Wl,-rpath,"$BUILD" "${RPATH_LINK[@]}"
"$BUILD/test_consumer"

echo "== all avui_c ABI acceptance checks passed"
