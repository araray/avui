# ADR-0007: Local SBOM format and the dependency-metadata registry

- **Status:** proposed (B03-P7 leaf artifact; coordinator proxy acceptance and owner — owner-ratified 2026-09-29 (P4: all ok)
  ratification review outstanding at the B03 integration gate — per [file 00, §1.2.3]
  the record exists so the artifact generators of B03-P7 freeze one deterministic
  format instead of leaving the selection to each downstream consumer).
- **Date:** 2026-09-06
- **Supersedes / reopens:** none — it makes the format selection that AVUI-SEC-020 /
  AVUI-SEC-022 and AVUI-PLG-016 require in order to be verifiable ("Delivery-pipeline
  inspection (SBOM presence)") but that no spec section or earlier ADR freezes.

## Context and new evidence

Three normative clauses require supply-chain artifacts, and none of them names a
format:

1. **AVUI-PLG-016** ([file 13, §14.3.4, Table 14.14]): "Released AVUI binaries and
   binding packages MUST be published with an SBOM enumerating their dependencies."
2. **AVUI-SEC-020** ([file 14, §15.2.4, Table 15.10]): "Released binaries, bindings,
   and the Python distribution MUST ship an SBOM, and registry/plugin metadata MUST
   carry origin and version with optional hash/signature verification outside core."
3. **AVUI-SEC-022** ([file 14, §15.2.4, Table 15.10]): "Every framework dependency
   MUST carry purpose/ownership rationale, supported version range, license review,
   and security-update policy in the dependency registry."

The phrase "the dependency registry" is normative but unimplemented: no file in the
repository enumerates framework dependencies with those four obligations. A grep of
`docs/specs/**` and `docs/decisions/**` confirms no SPDX/CycloneDX selection exists
anywhere ("SBOM" appears only as an acronym in glossary/risk rows). AVUI-PLG-015
additionally requires every plugin/package's origin/version/hash metadata to be
"surfaced in `doctor` and inspection output", which needs a deterministic projection
contract for `avui.registry-entry/v1` documents.

B03-P7 owns "a deterministic local SBOM in the spec/ADR-selected format": because the
spec selects nothing, this ADR makes the selection. It is an *artifact* decision
(B03-P7 produces artifacts, not publication — the B03 card: "This produces artifacts,
not a public release"); release-time publication wiring stays with B05/B07.

## Decision

### D1. SBOM format: SPDX 2.3 JSON

All locally generated SBOMs use **SPDX 2.3 JSON** (`spdxVersion: "SPDX-2.3"`,
`dataLicense: "CC0-1.0"`). Deterministic emission rules (verified by the focused
tests, `python/tests/test_dependency_registry.py`):

- fixed key set with canonical JSON serialization (sorted keys, 2-space indent,
  trailing newline) — two runs over identical inputs are byte-identical;
- `creationInfo.created` defaults to `1970-01-01T00:00:00Z` and is overridable only
  by an explicit `--created` flag, so no wall-clock time enters the artifact;
- `creationInfo.creators` are fixed strings (`Organization: AVUI project`, the tool
  identity) — no user, host, or path names;
- `documentNamespace` is a deterministic URI derived from artifact name and version
  (`https://spdx.org/spdxdocs/<artifact>/<version>`), not a random UUID;
- packages carry stable `SPDXRef-Package-...` identifiers derived from ecosystem and
  name; `packages` and `relationships` arrays are sorted; `filesAnalyzed` is `false`
  (file-level inventories are not claimed);
- dependency versions are resolved through an injectable resolver: the default
  resolver reads installed distribution metadata for the `python-runtime` ecosystem
  and reports `NOASSERTION` for `cpp-*` ecosystems (C++ build dependency versions are
  toolchain-resolved and cannot be honestly asserted from source); a resolved version
  that is absent fails the generation with a structured error rather than being
  silently asserted.

CycloneDX was rejected (see Alternatives): its strength (vulnerability/exploit
object model) duplicates obligations this project routes elsewhere (security-update
policy lives in the dependency registry per AVUI-SEC-022; signature/hash verification
is outside core per [file 13, §14.3.4]), while its determinism story needs more
narrowing than SPDX's simpler package/relationship model.

### D2. Dependency-metadata registry: root `dependencies.toml`, schema `avui.dependency-registry/v1`

One reviewable source file at the repository root — `dependencies.toml` — is the
dependency registry for both realizations. Closed field set per `[[dependency]]`
entry (all required; additional/unknown members are validation errors; the two
most-specific uniqueness keys are `(ecosystem, name)`):

| Field | Contract |
|---|---|
| `name` | Package identifier as its ecosystem spells it (`nlohmann_json`, `PyYAML`, `pytest`). |
| `ecosystem` | Closed set: `cpp-build`, `cpp-test`, `python-runtime`, `python-dev`. |
| `purpose` | Bounded (≤512) purpose/ownership rationale (AVUI-SEC-022 obligation 1). |
| `owner` | Bounded (≤128) owning component/team (AVUI-SEC-022 obligation 2). |
| `versionRange` | Supported version range in the frozen `avui.registry-entry/v1` `framework` comparator grammar ([file 13, §14.3.1]; reused, not reinvented) (obligation 3). |
| `license` | SPDX license expression (identifier grammar with `AND`/`OR`/`(` `)`/`WITH`; validated structurally — the identifier list itself is not frozen into the tool) (obligation 4, license side). |
| `licenseReview` | Object `{status, note}`; `status` ∈ closed set {`approved`, `approved-with-notes`} (obligation 4, review side). |
| `securityUpdate` | Object `{policy, note}`; `policy` ∈ closed set {`track-releases`, `pinned-review`, `vendored-frozen`} (AVUI-SEC-022 security-update policy). |
| `origin` | Optional `{uri, hash?}` with `hash` spelled `sha256:<64 hex>` when present (N-39; hash optional, verification outside core). |

Missing, malformed, or duplicate entries fail `validate`/`sbom` with structured
errors naming the dependency and field (the "malformed dependency metadata" and
"license/version absence" acceptance clauses of B03-P7).

### D3. Registry inspection projection: `avui.registry-inspection/v1`

`scripts/dependency_registry.py inspect` projects `avui.registry-entry/v1` documents
(the shared nine-kind contract of B03-P0) onto the deterministic inspection surface
that `doctor` and inspection output consume (AVUI-PLG-015): per entry — `name`,
`kind`, `version`, `origin`, `trustIsolation`, `capabilities` (sorted), `apiStability`,
`status`, `factoryStatus`, `priority`, `summary`, optional `deprecation`, and a
`dependencyLink` cross-referencing the dependency registry by `origin.package`
(registry entry name, version range, license, and the SBOM `SPDXRef` it would
receive). Ordering is the frozen Table 14.9-derived listing rule: `priority`
ascending, ties by lexicographic `name`. Entries whose `trustIsolation` is
`out-of-process-isolated` are listed with their metadata plus an explicit
`registrationNote` recording that a conformant 1.0 build refuses to register them
(ADR-0006 D1) — listed, never advertised as loadable. Unresolvable origin packages
remain listed and are counted in `summary.unlinkedOriginPackages` (visible, never
silent).

### D4. C++ public-surface manifest: `avui.cpp-api-surface/v1`

`scripts/generate_cpp_api_surface.py` produces the deterministic classified manifest
of the installed C++ surface (AVUI-API-003/004, AVUI-PLG-022):

- the header inventory is the CMake install set, parsed from `cpp/CMakeLists.txt`
  (`install(DIRECTORY ...)` calls, honoring `PATTERN ... EXCLUDE`) over
  `cpp/include` and `cpp/backends/ansi_vt/include` — a new install rule the policy
  does not cover is a missing-classification error, not a silently unlisted header;
- every installed header is classified into exactly one Table 12.4 tier
  (`stable-c-abi`, `public-cpp-api`, `internal`, `generated-bindings`) via
  longest-prefix rules in `cpp/api_surface_policy.toml`; headers under `avui/detail/`
  are internal by definition and MUST NOT appear in the install set (checked);
- every installed header's `#include` graph must stay within installed public
  headers (an include of a non-installed `avui/` header or `src/` header is an
  AVUI-API-003 reachability violation);
- namespace-scope named declarations (classes, structs, unions, enums, type aliases,
  free functions, namespace-scope values) are extracted by a fail-closed scanner:
  every namespace-scope statement must be recognized, every declaration must receive
  a Table 14.17 classification (header rule by default, explicit symbol override
  with unused-override detection), and every namespace must be inside the curated
  namespace set or an explicitly internal `…::detail` namespace — an unrecognized
  statement, unclassified declaration, or uncurated namespace fails generation with
  the header and line named ("unclassified public symbol failure");
- the manifest records the project version parsed from `cpp/CMakeLists.txt`
  (`project(avui-cpp VERSION …)`) and deprecation placeholders are closed like the
  Python manifest (no silent reclassification, AVUI-PLG-022 / AVUI-MAINT-002);
- symbol granularity is namespace-scope named declarations; class members ride their
  class (documented choice — the manifest is a classification surface, not a
  compiler-exact AST, and claims exactly what it checks).

### D5. Artifact ownership and non-publication

The generated artifacts are local and uncommitted except the C++ manifest snapshot
(`cpp/api_surface.json`, the drift-check baseline, mirroring the committed
`python/avui/api_surface.json` pattern). SBOMs are generated on demand
(`scripts/dependency_registry.py sbom --artifact python|cpp`) and are not committed,
because dependency versions depend on the resolving environment and no release
exists (ADR-0005 §3: artifacts stay `0.0.0` until release qualification).
Publication of SBOMs with released artifacts is B05/B07 scope.

## Alternatives considered and rejected

- **CycloneDX 1.5 JSON:** richer security object model, but the obligations it
  serves (vulnerability context, signatures) are normatively routed elsewhere
  (AVUI-SEC-022 dependency registry; hash/signature outside core), and its
  `serialNumber` URN and timestamp fields need more narrowing for deterministic
  emission than SPDX 2.3. Rejected as surplus model for the same determinism work.
- **A bespoke `avui.sbom/v1` JSON:** trivially deterministic, but it answers
  "what is inside this artifact" only for consumers who adopt a private format;
  AVUI-SEC-020's verification method ("Delivery-pipeline inspection") presumes an
  industry-recognizable bill. Rejected.
- **Committing generated SBOMs:** impossible to keep deterministic (versions are
  environment-resolved) and dishonest at `0.0.0` (no release exists). Rejected;
  generation command + tests are the deliverable.
- **Classifying C++ symbols from the compiled archive (`nm`):** symbol-exact but
  mangled-name-to-source mapping is lossy, toolchain-dependent, and cannot classify
  header-only entities. Rejected in favor of the fail-closed source scanner (D4),
  which claims exactly what it checks and fails loudly on the rest.

## Compatibility impact

No runtime code changes. New files: `docs/decisions/ADR-0007-…` (this file),
`dependencies.toml`, `scripts/dependency_registry.py`,
`scripts/generate_cpp_api_surface.py`, `cpp/api_surface_policy.toml`,
`cpp/api_surface.json`, plus focused tests under `python/tests/`. The Python API
surface generator gains one hardened rule (curated exports may not classify
`internal`) in its tooling file only. No CMake, `pyproject.toml`, generated Python
API snapshot, or package publication config is touched.

## Affected canonical requirement IDs

AVUI-PLG-015, AVUI-PLG-016, AVUI-PLG-022, AVUI-SEC-020, AVUI-SEC-022, AVUI-API-003,
AVUI-API-004 (artifact foundations; realization wiring of `doctor`/inspector output
remains with B03-O3 and the B03 integrator).

## Migration impact

None — no existing artifact is replaced. The dependency registry becomes the
canonical place a new framework dependency must be registered in; `pyproject.toml`
and CMake dependency declarations remain the realized-installation sources the
registry is audited against (drift diagnostics report the difference rather than
mutating either side).

## Acceptance record

Covered by the focused suites added in this task: registry validation (closed field
set, uniqueness, grammar failures, license/version absence), SBOM determinism and
SPDX structure, inspection projection determinism/cross-links/out-of-process
listing, and C++ manifest determinism, internal-header exclusion, and
missing-classification failure. Full-local-suite execution at integration is the
batch integrator's gate.
