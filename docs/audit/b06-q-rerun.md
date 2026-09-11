# B06 wave-2 — Q1–Q4 rerun against the integrated remediation

- **Worktree/branch:** `/av/data/swarm/avui/B06/QW`, `swarm/b06-qw`
- **Base:** `5889d9e` (fully integrated B06 wave-0+1)
- **Date:** 2026-09-11
- **Scope:** evidence-only rerun. **No production code was modified.**

Wave 2 of the B06 card: "rerun Q1–Q4 against the integrated remediation".
All harnesses already exist on the base; this run exercised them and recorded
what it found. Two defects surfaced (F1, F2 below); both are written up here,
not fixed, per the evidence-only contract.

## What ran

| Layer | Command (from worktree root) | Result |
| --- | --- | --- |
| Q1 property | `PYTHONPATH=$PWD/python /av/avalon/builds/pyenv/shims/pytest python/tests/property -q` | **46 passed** in 5.47 s |
| Q2 fuzz | `AVUI_LIB_DIR=/av/data/swarm/avui/B06/int/build/cpp ITERATIONS=2000 TIME_BUDGET=60 tests/fuzz/run_local.sh` | 12/12 C++ + 12/12 Python targets ran; **3 findings** (F1, F2) |
| Q3 faults | `PYTHONPATH=$PWD/python /av/avalon/builds/pyenv/shims/python -m avui.testing.faults --mode bounded` | **verdict=pass**, 17/17 scenarios, 20.10 s |
| Q4 bench | `PYTHONPATH=$PWD/python /av/avalon/builds/pyenv/shims/python -m avui.testing.bench --cpp-binary build-bench/avui_bench --out local/bench/records` | records written (`local/` gitignored); C++ 6/6 pass, Python 5/13 pass |

Q2 harness note: the C++ harness was built and run with
`AVUI_LIB_DIR=/av/data/swarm/avui/B06/int/build/cpp` (the integrated build at
the same commit as the base), rather than the README default B05 tree, to
match the wave-2 "integrated remediation" wording. The harness source compiled
and linked cleanly against the integrated headers — no new compile/link
diagnostics. Default mutation seed is `20260909` for both harnesses; Q2
findings are reproducible with that seed.

## Findings (write-up only; production fixes routed separately)

### F1 — [C++] `parse_data_source(",")` hangs unbounded (upstream yaml-cpp 0.7.0 `LoadAll`)

- **Harness finding:** `config-source` watchdog timeout at iteration 1121
  (seed `20260909`, observed 15.001 s, default per-input watchdog).
- **Minimal reproducer (1 byte, `,`):**

  ```cpp
  #include <avui/config/source.hpp>
  int main() {
      (void)avui::config::parse_data_source(",", "<repro>");  // never returns
      (void)avui::config::parse_app_source(",", "<repro>");   // never returns
  }
  ```

  Built against the integrated tree:
  `/usr/bin/g++ -std=c++17 -O1 -I cpp/include -o repro repro.cpp -L /av/data/swarm/avui/B06/int/build/cpp -lavui_config -lavui_core -lavui_terminal -lyaml-cpp -ldl -lcurses -lform`
  Both entry points were killed by `timeout 15` (exit 124).

- **Root cause / layer isolation:** `cpp/src/config/source.cpp:505` calls
  `YAML::LoadAll(std::string(text))`. With the system yaml-cpp **0.7.0**
  (`/usr/lib/x86_64-linux-gnu/libyaml-cpp.so.0.7.0`; the copy the AVUI build
  resolves, `yaml-cpp_DIR=/usr/lib/x86_64-linux-gnu/cmake/yaml-cpp`),
  `YAML::LoadAll(",")` loops forever, while the single-document
  `YAML::Load(",")` returns a Null node in 0 ms. The AVUI `max_bytes` /
  `max_nodes` ceilings are enforced *after* the YAML parse, so they cannot
  bound this. The Python/PyYAML path is unaffected: it fails immediately with
  `AVC-SYNTAX: expected the node content, but found ','`.
- **Impact:** a hostile or corrupt C++ config source / composed include
  (a leading-comma flow sequence) costs unbounded CPU — a local denial of
  service in the C++ host.
- **Owner:** C++ config/parser integrator (options: use the single-document
  parse path, or wrap/bound the yaml-cpp parse).

### F2 — [Python] source with zero YAML nodes raises `AttributeError`

- **Harness findings:** `config-source` crash at iteration 110 and
  `composition` crash at iteration 197 (seed `20260909`), both
  `AttributeError: 'NoneType' object has no attribute 'line'`.
- **Minimal reproducer:**

  ```python
  from avui.config.source import parse_data_source, parse_app_source
  parse_data_source("")           # AttributeError
  parse_app_source("   ")         # AttributeError
  parse_data_source("# comment")  # AttributeError
  ```

  Any source that `yaml.compose_all` parses to **zero** documents (empty,
  whitespace-only, comment-only) triggers it. `"---\n"` (one null node) and
  `"null"` are fine.

- **Root cause:** `python/avui/config/source.py:486` constructs
  `ScalarNode(_NULL_TAG, "")` with no mark, then `:488` converts it;
  `_location` at `:191` dereferences `node.start_mark.line`. `_location`
  guards `node is None` but not a missing `start_mark`.
- **Impact:** an empty/comment-only declarative file, or a composed include
  that is one, aborts every `load_data_source` / `load_app_source` caller
  instead of yielding the empty document.
- **Provenance:** pre-existing — `git blame` points to `979cde7` ("add safe
  config validation foundation"), not to any wave-1 remediation commit.

## Q4 p50/p95 (provisional ceilings reported, not chased)

C++ records (all `verdict=pass`):

| case | p50 (s) | p95 (s) |
| --- | --- | --- |
| cpp.frame.diff.120x40 | 0.000406 | 0.000421 |
| cpp.layout.nested.10x20 | 0.000921 | 0.001267 |
| cpp.tags.query.10k | 0.007409 | 0.008198 |
| cpp.parser.yaml.32k | 0.017436 | 0.020503 |
| cpp.queue.postdrain.4096 | 0.000000 | 0.000000 |
| cpp.abi.host.roundtrip | 0.000000 | 0.000000 |

Python records (8 of 13 exceed the provisional ceilings; the runner exits 1
on those verdicts):

| case | p50 (s) | p95 (s) | ceiling | verdict |
| --- | --- | --- | --- | --- |
| py.frame.full.5w.80x24 | 0.074070 | 0.083994 | 0.002 | fail |
| py.frame.incremental.120x40 | 0.170532 | 0.180990 | 0.016 | fail |
| py.frame.diff.120x40 | 0.016400 | 0.016678 | 0.004 | fail |
| py.layout.nested.10x20 | 0.005426 | 0.005572 | 0.004 | fail |
| py.tags.query.10k | 0.011057 | 0.016616 | 0.0125 | fail |
| py.parser.yaml.32k | 0.287144 | 0.297078 | 0.1 | fail |
| py.observability.frame.disabled | 0.172837 | 0.175862 | 0.096 | fail |
| py.observability.frame.enabled | 0.172930 | 0.201533 | 0.096 | fail (overhead x1.001) |
| py.binding.fanout.10x1000 | 0.000003 | 0.000003 | 5e-05 | pass |
| py.queue.postdrain.4096 | 0.000006 | 0.000007 | 6.25e-05 | pass |
| py.virtualization.window.100k | 0.000005 | 0.000005 | 0.016 | pass |
| py.snapshot.encode.1k | 0.024407 | 0.026872 | 0.05 | pass |
| py.control.envelope.roundtrip | 0.000126 | 0.000173 | 0.004 | pass |

The first Q4 pass ran concurrently with the Q2 fuzz run; a second pass run
alone reproduced the same eight Python misses (numbers slightly better), so
they are not a load artifact. Per the card these thresholds are provisional
and were not chased.

## Summary

- Q1 (46/46) and Q3 (17/17, pass) are fully green on the integrated tree.
- Q2 surfaced two real defects: **F1** (C++ unbounded hang, upstream
  yaml-cpp 0.7.0 `LoadAll` triggered via `cpp/src/config/source.cpp:505`) and
  **F2** (Python `AttributeError` on zero-node sources,
  `python/avui/config/source.py:486`). Neither is caused by the wave-1
  i18n/accessibility/R1–R2/typing remediation.
- Q4 produced records with p50/p95 above; 8 Python cases exceed provisional
  ceilings, 6 C++ cases pass.
- Native ctest and the full Python suite were **not** re-run in this task
  (integration figures of record: 2409/2409 native, 3202 passed / 19 skipped
  Python). No new failures were observed in the layers exercised here beyond
  F1/F2.
