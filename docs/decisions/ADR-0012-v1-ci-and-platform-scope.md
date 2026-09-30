# ADR-0012: V1 gating excludes CI; macOS out of V1 scope; Windows pending

- **Status:** accepted (owner decision 2026-09-29: "Remove CI as part of the
  items, CI is not a blocker for V1. Macos should not be expected for V1
  anymore. Windows is still in the list and I will give you a Windows
  machine to test/develop on.")
- **Affected requirements:** every progress-matrix row whose verification
  method or remaining clause names CI execution, the CI matrix, or
  non-Linux platform proof — concretely AVUI-MAINT-001…003 (MAINT-003's
  packaging/install-in-CI method), AVUI-DOC-012…015 (DOC-012's method),
  AVUI-PORT-001/003…009, AVUI-TEST-001…019 (platform-matrix clause), the
  AC tier records of file 15 that name CI tiers, and the release-journal
  `impossible-to-prove (deferred-owner)` verdicts tied to CI.
- **Supersedes:** the standing "CI explicitly deferred" phrasing scattered
  through `docs/progress_matrix.md` (the deferral is now a scope decision,
  not a pending item).

## Context

The recovered specification was written for an organization with a CI
matrix (packaging/install tests, platform tiers, coverage mapping). AVUI's
evidence discipline has been local-first from the start: deterministic
generators, seeded corpora, soak/failure-injection harnesses, ASan/UBSan
fuzz loops, and PTY acceptance — all runnable on the development and
aithusa hosts without any CI infrastructure. The owner has repeatedly
directed that CI be ignored entirely, and the 2026-09-29 direction makes
that a gating rule rather than a deferral: **a clause whose only
outstanding work is "run it in CI" does not keep a V1 row Partial.**

Platform scope follows the same host-reality logic. All development,
measurement, and acceptance evidence is Linux (x86_64 local + aarch64
aithusa). macOS has never been available in this project and the owner has
removed it from V1 expectations. Windows mechanisms are implemented
(portable code paths, degraded terminal modes, the PLG-026 Windows fd
branch compiled out pending a real target) and **Windows stays expected
for V1**, pending the Windows machine the owner will provide; until that
host exists, Windows execution proof is an explicitly open, owner-gated
item — not silently dropped.

## Decision

1. **CI is out of V1 gating.** A requirement whose local, deterministic
   evidence exists is not held Partial by the absence of CI execution.
   Where a verification method literally names CI (MAINT-003, DOC-012),
   the local equivalent of that method satisfies V1: for packaging/install,
   the external-consumer CMake/pkg-config exercise plus the Python dist
   build and installed-package example runs are the accepted evidence.
   CI may be added post-V1 as pure infrastructure work with no
   requirement-status effect.
2. **macOS is removed from V1 expectations.** Rows that were Partial
   solely on macOS execution proof no longer carry that clause. macOS
   support remains a documented portability posture (POSIX paths,
   terminfo discipline), revisit post-V1.
3. **Windows remains in V1 scope, gated on hardware.** The owner will
   provide a Windows machine; until then, rows whose remaining work is
   Windows execution proof stay Partial with that exact, single reason
   recorded ("pending the owner-provided Windows host"), and no work is
   invented to simulate it.

## Consequences

- The progress matrix is re-audited under this policy: rows stale for
  other reasons are corrected on their own evidence, CI-only residuals no
  longer block, and the recount reflects the policy, not a re-grading of
  technical work.
- The release journal's `impossible-to-prove (deferred-owner)` verdicts
  for CI-matrix criteria become `out-of-scope (ADR-0012)` in future
  entries; existing reconstructed entries are historical records and are
  not rewritten.
- Traceability is preserved: this ADR is the citable authority for every
  status change made under the policy.
