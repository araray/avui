# Headless test suite (reference application)

The fourth application/extension reference app (Table 16.14): a
self-contained demonstration of AVUI's testing stack for application
authors — **virtual time** (the workload runs entirely under
`VirtualClock`; no wall clock is read), **goldens** (each rendered frame
compared against the committed fixtures through `avui.testing.golden`
with readable unified diffs), and **record/replay** (the scripted
session is captured through the real `avui.record/v1` application
recorder and verified by decoding the finalized artifact).

## Run

```sh
# Python (from the repository root)
python examples/reference/headless_test_suite/python/headless_test_suite.py
python examples/reference/headless_test_suite/python/headless_test_suite.py --record /tmp/session.json
python examples/reference/headless_test_suite/python/headless_test_suite.py --replay /tmp/session.json
python examples/reference/headless_test_suite/python/headless_test_suite.py --write-goldens
```

The default mode is the self-check: goldens must match, and the exit
code is zero only when they do. `--record` writes one deterministic
`avui.record/v1` session; `--replay` decodes and verifies it.

## Test

```sh
cd python && pytest ../examples/reference/headless_test_suite -q
```

## Scenario families

AC-TEST (Table 16.6): deterministic headless rendering, virtual-time
scheduling, golden stability, recording verification. Cited by the
acceptance pack `tests/acceptance/reference_apps_r2` once registered.

## Regenerating fixtures

`--write-goldens` re-renders and rewrites `fixtures/frame-*.display.txt`;
the test suite asserts regeneration is byte-stable, so accidental drift
fails loudly instead of silently rebasing the goldens.
