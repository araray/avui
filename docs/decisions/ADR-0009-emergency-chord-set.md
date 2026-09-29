# ADR-0009: Emergency chord set is F10/F12

- **Status:** accepted (owner decision 2026-09-28: `keep-F10-F12`;
  recorded on the owner decision sheet)
- **Supersedes:** the chord enumeration of [file 04, §5.6.6] as written
- **Affected requirements:** AVUI-EVT-009 (reserved chord clause)

## Context

File 04 §5.6.6 enumerates the reserved, unshadowable emergency chords as
Ctrl+Q (quit), F10, and Ctrl+\ (diagnostics). Both implementations
instead reserve **F10** (diagnostics overlay) and **F12** (force-quit
confirmation chord), treating Ctrl+Q and Ctrl+\ as ordinary shadowable
framework defaults. The B07-S1 acceptance pack (AC-05) found the
divergence and asserted the implemented set with the discrepancy routed
to the owner.

## Decision

The implemented set is normative: **F10 and F12 are the reserved,
unshadowable emergency chords.** Ctrl+Q and Ctrl+\ remain ordinary,
rebindable framework defaults. The file 04 §5.6.6 text is amended to
match; no code changes.

## Why

- F10/F12 have shipped through the entire B-series with tests, PTY
  proofs (the double-press force-quit confirmation through the real
  runner), and the AC-05 pack asserting them end-to-end.
- Rebinding to the spec set would break every existing application
  binding F12 and require a migration note for no functional gain.
- The spec enumeration predates the implementation of the confirmation
  chord UX (single press = cancel foreground; double press within 1 s =
  force-quit dialog), which F12's "nothing else binds it" position
  makes safe.

## Consequences

- File 04's AVUI-EVT-009 normative row now names F10/F12; the governing
  ledger is regenerated in the same change set.
- Applications may bind Ctrl+Q and Ctrl+\ freely; the framework will not
  steal them.
- The AC-05 pack's assertions (already asserting F10/F12) become the
  conformance proof with no declared difference.
