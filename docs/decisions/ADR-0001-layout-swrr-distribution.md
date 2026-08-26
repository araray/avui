# ADR-0001: Smooth-weight-round-robin (SWRR) distribution in the layout engine

- **Status:** proposed
- **Date:** 2026-08-26
- **Supersedes / reopens:** none directly — flags a defect in the drafting of
  AVUI-LAY-003/AVUI-LAY-004 in `docs/specs/04-rendering-layout-input.md` §5.4
  rather than a ratified D/C decision. If the spec text is corrected, this ADR
  becomes the record of the correction's rationale.

## Context and new evidence

Spec §5.4 prescribes integer-only deterministic distribution (fixed → percent
→ auto → fr) with two binding properties: sum-exactness and monotonicity
(AVUI-LAY-003/004). During M2c implementation, the spec-literal
"floor + leftover-to-highest-priority" remainder rule was found to be
**non-monotonic**: e.g. weights 3,1,1,3 going from remainder R=5 to R=6 moves
a cell *away* from a track that already received one — violating AVUI-LAY-004.
The counterexample is pinned in `cpp/tests/layout/` as
`ApportionmentMonotonicityCounterexample`.

## Decision

The C++ layout engine uses smooth weighted round robin (SWRR) for fr/weighted
apportionment: prefix-consistent, monotone, within 1 cell of fair share, and
identical to the spec-literal rule for equal weights. Sum-exactness is
preserved for all unit kinds.

## Affected canonical requirement IDs

- AVUI-LAY-003 (sum-exactness): satisfied as specified.
- AVUI-LAY-004 (monotonicity): satisfied by SWRR for constant-claim layouts
  and cells+percent mixes. **Caveat:** simultaneous percent floor crossings can
  transfer ±(k−1) cells to lower-priority tracks, so monotonicity is currently
  property-tested only over constant-claim layouts; whether §5.4 should
  constrain percent tracks the same way is an open spec-clarification question
  for the file 04 owner.

## Affected chapter files

- `docs/specs/04-rendering-layout-input.md` §5.4 — distribution algorithm
  wording should name SWRR (or an equivalent prefix-consistent rule) instead of
  the floor+leftover literal.

## Migration impact

None for users (M2c is the first layout implementation). Python realization
must use the identical SWRR rule to keep the conformance parity suite green
(D-34); this is recorded in AGENTS_CONTEXT.md.
