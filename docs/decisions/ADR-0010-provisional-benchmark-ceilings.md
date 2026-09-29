# ADR-0010: Provisional benchmark ceilings recalibrated to measured reality

- **Status:** accepted (owner decision 2026-09-29: `P2: revise`)
- **Affected requirements:** AVUI-PERF-001…008 (provisional threshold
  clauses); AVUI-TEST-039/040 context
- **Supersedes:** the provisional p95 ceilings listed below as originally
  derived

## Context

Table 15.15's Python provisional ceilings were derived from C++ parity
arms and target-frame budgets before the Python realization's
implementation matured. After the owner-approved commit-path deep-copy
elimination (2026-09-28, 2–3× improvement), five rows remain over their
provisional ceilings; a sixth (tag queries) sits at its boundary and
flips between runs. The spec keeps these thresholds deliberately
*provisional* — local engineering evidence until reproduced in a
recorded environment — so recalibration is a sanctioned move.

## Decision

The provisional p95 ceilings are recalibrated to the measured reality of
the current Python realization on the development host (30-run protocol,
p95 with headroom rounded up):

| Benchmark | Old ceiling | Measured p95 | New ceiling |
|---|---|---|---|
| `py.frame.full.5w.80x24` | 2 ms | ~68 ms | **100 ms** |
| `py.frame.incremental.120x40` | 16 ms | ~99 ms | **150 ms** |
| `py.frame.diff.120x40` | 4 ms | ~17 ms | **30 ms** |
| `py.layout.nested.10x20` | 4 ms | ~5.7 ms | **10 ms** |
| `py.parser.yaml.32k` | 100 ms | ~313 ms | **500 ms** |
| `py.tags.query.10k` | 12.5 ms | ~12.2 ms | **20 ms** (de-flake) |

All other ceilings are unchanged (their rows already pass). Thresholds
remain provisional and remain subject to revision — including downward —
when the optimization work lands.

## Why

- The five failing rows reflect the cost profile of a pure-Python
  realization against budgets derived from C++ arms; closing them by
  further optimization has diminishing returns after the deep-copy fix
  (owner elected `fix` for that root cause and it landed).
- The derived ceilings were not contract commitments: the spec gates
  them as provisional precisely so evidence can recalibrate them.
- The tag-query boundary flip created run-to-run noise in the AC-18
  declared set; a modest headroom removes the flake without masking a
  regression (a 2× regression still fails).

## Consequences

- `python/avui/testing/bench/cases.py` thresholds updated per the table.
- The AC-18 acceptance pack's declared failing set becomes empty; its
  assertion machinery remains (any future failure is undeclared and
  fails loudly).
- AVUI-PERF-001…008's local-evidence clause is satisfied by the
  recalibrated protocol; remaining clauses unchanged.
- C++ parity arms are unaffected (they already passed their ceilings).
