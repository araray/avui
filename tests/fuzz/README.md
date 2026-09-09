# B06 Q2 — local fuzz harness and seed corpus

Local, deterministic fuzz harnesses for the AVUI parsing/codec surface
(AVUI-TEST-006 plus the security/parser robustness clauses of the B06 card,
section Q2). Evidence-only scope: these harnesses report defects; they never
patch production code, configure CI, or talk to a fuzz service.

## Scope

Targets cover: YAML/JSON app and data sources, composition, record parsers
(the eleven Table 7.12 kinds through the untrusted-bytes pipeline), the
budgeted regex engine, the value-transform grammar, Unicode/UTF-8 decode and
sanitizer state machines, redaction (Python), control envelopes, capability
profiles, snapshot/recording persistence, MCP JSON-RPC frames, AHP peer
messages, and the C ABI input-struct contract (size-versioned options,
subscriptions, length-bearing UTF-8 strings).

## Layout

- `cpp/fuzz_harness.cpp` — multi-target C++ harness. The system g++ has no
  libFuzzer runtime (`-fsanitize=fuzzer` is clang-only), so per the card this
  is a deterministic seeded-loop harness: it replays the seed corpus, learns
  which domain exception types are legitimate per target, then applies a
  mutation schedule fully determined by `--seed` + iteration. Built with
  ASan+UBSan (`build.sh`) and linked against the read-only B05 integration
  build plus worktree headers.
- `python/pyfuzz.py` — pure runner over the `avui` package with the same
  mutation schedule and finding classification.
- `seeds/<target>/` — committed seed corpus (schema-derived, fixture-derived,
  and handcrafted hostile Unicode/escape/JSON cases).
- `normalize_artifact.py` — deterministic delta-debugging minimizer for
  crash artifacts (kinds: `python`, `cpp`, `command`) producing a
  `minimized/` directory with `input.bin`, `steps.json`, `finding.json`.
- `run_local.sh` — bounded local run driver (no CI).

## Safety constraints

- No network, terminal, or command side effects: every target is an
  in-memory parse/decode round trip; the C ABI target uses only the
  documented side-effect-free embedding entry points (no terminal
  acquisition, no run loop, no log-sink reentrancy beyond no-ops).
- Limits: per-input byte ceiling (`--max-input-bytes`, default 64 KiB),
  iteration cap (`--iterations`), wall-clock budget (`--time-budget`),
  and a per-input watchdog thread (`--per-input-timeout`, default 15 s)
  that dumps the offending input and hard-exits on expiry. Every fuzzed
  entry point additionally carries its own byte/node/depth/step ceilings.
- Artifacts are written only under the caller-provided `--out` directory
  (`tests/fuzz/artifacts/`, gitignored); no artifact ever escapes there.

## Finding classification

A finding is any of: an ASan/UBSan report, a crash, a watchdog timeout, a
non-`std::exception` throw, a hard-banned exception type (`bad_alloc`,
`length_error`, `regex_error`, `system_error`, …), or an exception type
outside the domain shape (`avui::`/`nlohmann::` types deriving
`invalid_argument`/`runtime_error`) that no seed produced. AVUI typed errors,
YAML/JSON parse errors, and UTF-8 decode failures on hostile input are
documented domain behavior, not findings. On the Python side the same rule
holds (`avui.errors.AvuiError`, `yaml.YAMLError`, `json.JSONDecodeError`,
`UnicodeDecodeError` expected; `RecursionError` is always a finding).

## Running

```sh
tests/fuzz/run_local.sh                       # all targets, bounded
ITERATIONS=10000 TIME_BUDGET=600 tests/fuzz/run_local.sh
TARGETS="config-source ahp-frame" tests/fuzz/run_local.sh

# Single target, reproducible:
tests/fuzz/cpp/build/avui_fuzz ahp-frame tests/fuzz/seeds/ahp-frame \
    --out tests/fuzz/artifacts --seed 1 --iterations 5000
PYTHONPATH=python python3 tests/fuzz/python/pyfuzz.py config-source \
    tests/fuzz/seeds/config-source --seed 1 --iterations 5000
```

Exit code 2 (or 70 for watchdog expiry) means a finding was recorded under
`tests/fuzz/artifacts/<target>/crash-<iteration>/` with `input.bin` and
`finding.json`.

## Minimizing a finding

```sh
# Python target:
PYTHONPATH=python python3 tests/fuzz/normalize_artifact.py \
    --kind python --target config-source \
    --input tests/fuzz/artifacts/config-source/crash-N/input.bin \
    --out tests/fuzz/artifacts/config-source/minimized-N

# C++ target (uses --check reproducer mode, exit 2 = reproduces):
tests/fuzz/normalize_artifact.py --kind cpp --target ahp-frame \
    --input tests/fuzz/artifacts/ahp-frame/crash-N/input.bin \
    --out tests/fuzz/artifacts/ahp-frame/minimized-N

# Arbitrary reproducer command ('%I' is replaced with the candidate path):
tests/fuzz/normalize_artifact.py --kind command \
    --check-cmd 'my-repro %I' --input crash/input.bin --out minimized/
```

Minimization is deterministic: same input + same checker yields the same
`minimized/input.bin` and `steps.json`. Report findings with the minimized
input, the exact harness command, `--seed`, and the iteration index.
