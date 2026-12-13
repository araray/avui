# ADR-0013: Style-cascade boundary (D-17 reaffirmed)

- **Status:** accepted (owner directive 2026-12-12, "leverage swarms to
  implement such design" — the implementation authorization under which
  DESIGN/22-roadmap.md schedules R0; the roadmap's §Ratification
  path and R0/R2 rows make this record an explicit batch gate,
  required before STY-008…012 ratify and before R2 enters; DESIGN/11
  §F2 proposes exactly this record)
- **Date:** 2026-12-12
- **Supersedes / reopens:** D-17 — **reaffirmed, not reversed** (spec
  §1.2.3; ratified row, spec §1.2.1 decision log: "Semantic tokens +
  typed styles + bounded selectors; no full CSS", rejected "Full
  CSS-like cascade; literal styles only", applied in file 04). This
  record codifies the precise cascade boundary D-17 deferred to the
  styling-owning part; it is the record Part 01's phasing rule
  requires before Part 11's design ("the part owning the
  style-cascade boundary queues its D-17 ADR before design", quoted in
  DESIGN/11 §Design).

## Context and new evidence

D-17 bounded styling but left the exact boundary unwritten; Part 01's
phasing rule deferred writing it to the styling-owning part and made
that ADR a precondition of the part's design (DESIGN/11 §Design, F2
motivation). Every Part 11 feature either fits inside the boundary or is
rejected by it, so the boundary must be explicit before any of the
part's rows ratify. DESIGN/22-roadmap.md §Ratification path queues
this record first — before the STY-008…012 bundle ratifies and
before batch R2 enters — and confirms it is the next free ADR number
(on disk: ADR-0000…0012; nothing else is drafted).

New evidence (DESIGN/11 §F2, 2026-12-12):

- The shipped implementation already runs the cascade the boundary names
  — bounded selectors, declaration-order resolution, the fixed tier
  chain, `TokenTable` as the sole value indirection — ratified as
  AVUI-STY-001…007 in file 04 and mirrored across both runtimes
  (`python/avui/style/{engine,resolve,selector,tokens,theme}.py`; C++
  `style/resolve.hpp`).
- A CSS subset was evaluated and rejected on recorded cost (DESIGN/11
  §F2, "Why not a CSS subset"): textual's TCSS buys author
  expressiveness and costs a 6-tuple specificity sort with tie-breaker
  semantics that resist bounded diagnosis; a `StylesheetErrors`
  renderable plus fuzzy-suggestion machinery — an entire error-UX
  surface; stateful pseudo-classes excluded from the apply cache, a
  second cache path; and ~95 writable properties, each a dual-runtime
  parity obligation and a new bounds surface. AVUI's consumers (Wairu
  palettes, declarative YAML) need named themes and tokens, not author
  CSS.
- Determinism: declaration-order resolution is O(rules) with no
  specificity sort; document order is the only order.

## Decision

1. **The existing bounded cascade is the boundary.** It comprises:
   - bounded selector compounds — type, `#id`, `.class`, `:state` —
     combined descendant-only;
   - declaration-order-only resolution: document order is the only
     order; no specificity sort;
   - the fixed six-tier chain (`defaults → class_rules → tag_rules →
     instance_style → overlays`; part rules resolve over the base via
     `resolve_part` + `class_part_rules`);
   - the `TokenTable` as the sole value indirection.
2. **Added to the boundary as closed enumerations, not a language:**
   - theme scopes (F6) — one optional compiled-theme pin per subtree;
   - instance part styles (F7) — one per-widget part-style surface
     (`set_instance_part_style`), one new resolution tier after
     `instance_style`;
   - border edge masks (F9) — one flag argument to glyph-set
     selection;
   - two new `Attr` bits (F1) — the well-supported core attributes
     double underline and conceal.
3. **Rejected:** a CSS property language, specificity arithmetic,
   `!important`, `$variable` substitution syntax, structural
   pseudo-classes, and free-form author stylesheets. D-17's rejected
   alternatives stand.
4. Any future property language, specificity rule, or
   variable-substitution syntax reopens D-17 via a superseding ADR
   (spec §1.2.3).

## Affected canonical requirement IDs

AVUI-STY-008…012 — **PROPOSED** in DESIGN/11 §Requirements; this
record is the roadmap's precondition for their ratification: STY-008
attribute-set completion (F1), STY-009 inline markup grammar (F3),
STY-010 curated theme catalog (F4), STY-011 deterministic theme
derivation (F5), STY-012 theme scopes (F6). The roadmap's
ratification queue places Part 11's bundle at R2, with engineering
queued in R2 (STY-008/009/010/012) and R3 (STY-011); the part's
later proposed rows (STY-013…017, R3) ratify inside the same boundary.
No ratified requirement ID is deprecated, renumbered, or reissued:
AVUI-STY-001…007 (file 04) stand unchanged — this record codifies the
boundary they already implement.

## Affected chapter files

`docs/specs/04-rendering-layout-input.md` — file 04 owns styling: the
ratified AVUI-STY-001…007 rows live there (STY-001 cites [SRC-C
D-17]; D-17's "applied in" column names file 04), and the proposed
STY-008…012 rows arrive there with their R2/R3 ratification bundles.
No file-04 text changes in this record. The traceability matrix
(file 15) records this ADR's gating in the same change set (spec
§1.2.3).

## Migration impact

None. R0 is a records batch — no code motion. The boundary describes
the cascade that already exists in both runtimes, so no code, config,
or user action is required or implied by this record. STY-008…012
engineering lands in batches R2/R3 per DESIGN/22-roadmap.md (R2:
STY-008/009/010/012; R3: STY-011), inside this boundary.
