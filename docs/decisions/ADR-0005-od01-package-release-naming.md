# ADR-0005: OD-01 public and release naming (completes the D-25 availability review)

- **Status:** accepted (coordinator proxy, 2026-09-03; owner ratification review pending at the B00 batch gate) — was: proposed — owner-ratified 2026-09-29 (P4: all ok)
- **Date:** 2026-09-03
- **Supersedes / reopens:** completes the deferred half of D-25 (release
  naming); closes open decision OD-01 of `docs/specs/15-acceptance-roadmap-migration.md`
  §16.5.2 (Table 16.19) upon approval. Per `docs/specs/00-governance.md` §1.2.3
  the closure must be recorded by the integrator as a new append-only decision
  row (suggested `D-35 — OD-01 package/release naming adopted per ADR-0005`,
  applied in file 00 §1.3.3, file 11 §12.1.2, file 12 §13.4.1, file 15 §16.5.2);
  the D-25 row itself is annotated, never rewritten.

## Context and new evidence

D-25 fixed the project name as **AVUI** and deliberately deferred package and
release naming for the C++ and Python distribution artifacts to an availability
review (`docs/specs/00-governance.md` §1.3.3, D-25 row; `docs/specs/15-acceptance-roadmap-migration.md`
§16.5.2, Table 16.19 OD-01). The deferral is now the blocking item for:

- AVUI-MAINT-028 (OD-01 must close before the consolidated Markdown/DOCX
  deliverables of file 00 §1.3.2 are produced);
- B05 (C ABI, host, bindings, packaging — its card lists "B00 OD-01 naming
  decision integrated" as a prerequisite), whose stable C ABI symbols, generated
  bindings, installed CMake targets, version scripts, and package metadata must
  not each freeze a different spelling;
- B07 (release qualification and consolidated named documents — its card
  requires OD-01 closed before consolidated named release documents).

Every naming surface that will freeze at first release is currently either
spec-fixed (CMake namespace, `avui_c` symbol shapes, Table 14.3 path
components, extras names) or unset (Rust wrapper crate, Go module path, C#
namespace/package, Swift module, Python distribution confirmation, header
filename for the generated C ABI, cache/config path roots). Until this ADR is
approved, `python/pyproject.toml` carries an explicit "provisional" note
pending this review, and `docs/specs/12-python-implementation.md` §13.4.1
labels the distribution names "descriptive pending the D-25 naming review".

This ADR is the availability review the deferral called for. It was performed
as **read-only registry queries and local in-tree collision checks** on
2026-09-03; no package was published, reserved, or squatted, and no CI or
workflow file was used or created.

### Availability evidence (checked 2026-09-03, read-only)

| Registry / namespace | Name checked | Result | Method |
|---|---|---|---|
| PyPI JSON API | `avui` | free (404) | `GET pypi.org/pypi/avui/json` |
| PyPI JSON API | `avui2`, `avui3` | free (404) — the legacy AVUI 1.x / AVUI2 codebases were never published there | same |
| PyPI JSON API | fallbacks `avui-tui`, `avui-py`, `avui-core` | free (404) | same |
| crates.io API | `avui` | free ("does not exist") | `GET crates.io/api/v1/crates/avui` |
| crates.io API | `avui-sys` | free ("does not exist") | same |
| NuGet flat container | `Avui`, `Avui.Core` | free (404) | `GET api.nuget.org/v3-flatcontainer/<id>/index.json` |
| GitHub | `github.com/avui`, `github.com/avui-project` organizations | free (404) | HTTP check |
| DNS | `avui.dev` | no record — available in principle, but **not** relied on (see rejected alternatives) | `getent hosts` |
| DNS | `avui.org` | **resolves to an unrelated site — unavailable** | `getent hosts` |

Local in-tree collision checks (same date): every C/C++/Python name proposed
below either already exists in the tree with exactly that spelling
(`avui_core`, `avui_config`, `avui_terminal`, `avui-run`, `AVUI::` export
namespace, `AVUIConfig.cmake`, `avui-*.pc`, import package `avui`, console
script `avui`) or names a surface nothing exists for yet (`avui_c`, `avui_mcp`,
`avui_ahp`, `avui-host`, `avui-reset`, `avui-sys`, bindings, `avui/avui_c.h`);
no collision was found. Availability is point-in-time evidence, **not** a
reservation: B07's release phase must re-run the PyPI/crates.io/NuGet checks
immediately before first publication and then apply the fallback rule below.

## Decision

### 1. Canonical naming table (consumed by B05 and B07)

Status column: **as-implemented** = already in the tree with this spelling and
this ADR freezes it; **new** = not yet implemented, frozen by this ADR, owner
noted; **reserved** = name is set aside by this ADR, owner decides details.
`0.0.0` in the version column reflects the versioning policy of §3.

| # | Surface | Canonical value | Status | Owner / notes |
|---|---|---|---|---|
| 1 | Project display name | **AVUI** | as-implemented | D-25; never re-spelled (`Avui`, `AVUi`, …) in prose or metadata |
| 2 | Implementation labels | `AVUI/C++`, `AVUI/Python` | as-implemented | descriptive only, never package names (file 00 §1.3.3) |
| 3 | Root CMake superproject | `project(avui VERSION 0.0.0 LANGUAGES CXX)` | as-implemented | umbrella build only |
| 4 | C++ CMake project / source package | `avui-cpp` (`project(avui-cpp VERSION 0.0.0 …)` in `cpp/CMakeLists.txt`) | as-implemented | name of the embeddable C++ source distribution |
| 5 | CMake package-config name | `AVUI` (`find_package(AVUI CONFIG)`, `AVUIConfig.cmake`, `AVUIConfigVersion.cmake`) | as-implemented | mandated by file 11 §12.1.2 |
| 6 | CMake exported target namespace | `AVUI::` (`install(EXPORT AVUITargets NAMESPACE AVUI::)`) | as-implemented | components `core`, `render`, `terminal`, `config`, `cli`, `c` |
| 7 | CMake target names | `avui_core`, `avui_render` (INTERFACE alias of merged render), `avui_terminal`, `avui_config`, `avui_cli`, future `avui_mcp`, `avui_ahp` | as-implemented | file 11 Table 12.1; `avui_render` merge per AVUI-CPP-003 |
| 8 | In-tree lowercase aliases (`avui::core`, `avui::terminal`, `avui-run`, …) | build-tree conveniences only | as-implemented | **not** part of the public naming contract; the installed export is `AVUI::` exclusively |
| 9 | C/C++ library basenames | `libavui_core`, `libavui_terminal`, `libavui_config`, `libavui_c` (`.a`/`.so`/`.dylib`; Windows `avui_core.lib/.dll` …) | as-implemented | no cross-release C++ link compatibility (Table 12.4); soname/SOVERSION scheme is B05 K1's within the constraint: `avui_c` soname follows the C ABI major only |
| 10 | Header install namespace | `<prefix>/include/avui/**`; internal code under `avui/detail/**` (when visibility work lands) | as-implemented / reserved | file 11 Table 12.4; `AVUI_API` export macro spelling is spec-fixed (AVUI-CPP-011) |
| 11 | Generated C ABI header | `<prefix>/include/avui/avui_c.h` | new | B05 A1 (header not yet implemented; frozen now so nothing else claims the path) |
| 12 | C ABI symbol prefix | `avui_` — functions `avui_<object>_<verb>`; types `avui_<name>_t`; opaque handles `avui_<type>_h`; `avui_abi_version()` | as-specified (Schema 12.1) / reserved | file 11 §12.3.1; `avui_c` facade target `avui_c` |
| 13 | C ABI version | `avui_abi_version()` returns packed `major<<16 + minor` (= `0x00010000` for 1.0) at first `avui_c` release; additive within major per AVUI-ABI-009 | reserved | B05 A1 |
| 14 | Executables | `avui-run` (C++ declarative runner), `avui-host` (out-of-process host), `avui-reset` (terminal-reset tool path of AVUI-REL-014) | `avui-run` as-implemented; `avui-host` as-specified; `avui-reset` reserved | B05 H1/E1 owns `avui-host`/`avui-reset` details; hyphenated lowercase is the executable convention |
| 15 | Python distribution name | **`avui`** on PyPI | new | availability verified above; fallback rule §5 |
| 16 | Python import package | `avui` | as-implemented | **frozen for the project lifetime** — AVUI-PY-003's curated surface (`from avui import Application`, `avui.widgets`, …) depends on it; any future distribution rename must keep the import name |
| 17 | Python console script | `avui` (`avui = avui.cli:main`) | as-implemented | AVUI-PY-023 |
| 18 | Python extras | `mcp`, `ahp`, `http`, `devtools`, `compat` (release extras, Table 13.9); `dev` (development/test only, outside the release extras matrix) | as-implemented | extras spell as `avui[mcp]`, `avui[ahp]`, … per file 10 §11.1.1 / file 12 §13.4.1 |
| 19 | Rust crates | `avui-sys` (generated FFI) + `avui` (safe wrapper) | `avui-sys` as-specified (Table 12.6); wrapper name new | availability verified above; B05 R1 |
| 20 | Go module | `github.com/avui-project/avui-go`, root import package `avui`; pure-Go host mode in `avui/host` | new | module path is owned by the repo the project controls; a vanity domain (`avui.dev/…`) requires domain ownership and is a recorded future option, not a dependency; B05 G1/G2 |
| 21 | C# | namespace `Avui`, assembly `Avui`, NuGet package `Avui`; native runtime packages, if any, use the runtime-store pattern `Avui.<rid>` (e.g. `Avui.linux-x64`) | namespace/package new; native pattern reserved | P/Invoke over `avui_c` (Table 12.6); B05 D1/K1 |
| 22 | Swift | module `Avui`, C-interop shim target `CAvui` wrapping `avui_c`; distributed via SwiftPM from the bindings repository | new | B05 S1 |
| 23 | Schema ID namespace | `avui.<area>/v<major>` — lowercase, dot-separated, `/vN` version suffix (e.g. `avui.app/v1`, `avui.snapshot/v1`, `avui.control/v1`, `avui.error/v1`, `avui.record/v1`, `avui.caps/v1`, `avui.session/v1`, `avui.selection/v1`, `avui.event/v1`, `avui.capability/v1`, `avui.sample/v1`, `avui.pkg/v1`, `avui.display/v1`, `avui.binding/v1`, `avui.audit/v1`, `avui.auditlog/v1`, `avui.lints/v1`, `avui.profiles/v1`) | as-implemented | frozen; independent of any distribution rename; future revisions go `avui.app/v2` per file 07 §8.1.4 |
| 24 | Schema file names | JSON Schema documents: `<schema-id with "/"→".">.schema.json` (e.g. `avui.app.v1.schema.json`); non-Schema catalogs keep their existing names (`avui.control.operations.v1.json`, `avui.profiles.v1.json`, `avui.lints.v1.json`) | as-implemented | `.schema.json` suffix is reserved for JSON Schema documents; generated copies under `python/avui/schemas/` stay byte-identical mirrors of `schemas/` |
| 25 | Environment-variable prefix | `AVUI_` is reserved project-wide (runtime vars, worker IPC vars, CMake options, feature macros, export macro) | as-implemented | currently implemented: `AVUI_CPU_WORKER`, `AVUI_WORKER_CWD`, `AVUI_WORKER_IPC_FD`, `AVUI_WORKER_IPC_READ_HANDLE`, `AVUI_WORKER_IPC_WRITE_HANDLE`, `AVUI_WORKER_PARENT_PID`, `AVUI_WORKER_PEER_ID`, `AVUI_WORKER_VIEW_ID`; OS/third-party names (`XDG_*`, `LOCALAPPDATA`, `TERM`, `COLORTERM`, `TERM_PROGRAM`, `NO_COLOR`, `LC_ALL`, `LANG`, `PATH`, `PYTHONPATH`) are never re-prefixed. `AVUI_RUNNER` existed in the retired `avui-run` subprocess bridge and is a **retired name**: do not reuse it for a different meaning |
| 26 | Env-var naming for future settings | `AVUI_<TOPIC>_<NAME>` UPPER_SNAKE; worker/IPC internals stay namespaced under `AVUI_WORKER_*` / `AVUI_CPU_WORKER` | new | new ambient-readable variables need a normative owner before introduction |
| 27 | Default state paths | exactly Table 14.3: `$XDG_STATE_HOME/avui/<app>/` (default `~/.local/state/avui/<app>/`), `~/Library/Application Support/avui/<app>/`, `%LOCALAPPDATA%\avui\<app>\`; primary `<app>.snapshot.json`, backup `.bak`, lock `<app>.lock` | as-implemented | both runtimes already use the `avui` path component (`python/avui/persistence/storage.py`, `cpp/src/persistence/storage.cpp`) |
| 28 | Default cache paths | `$XDG_CACHE_HOME/avui/<app>/` (default `~/.cache/avui/<app>/`), `~/Library/Caches/avui/<app>/`, `%LOCALAPPDATA%\avui\<app>\cache\` | new | nothing reads/writes these yet; B06/B07 must add the normative row and implementation before first use |
| 29 | Default config paths | `$XDG_CONFIG_HOME/avui/<app>/` (default `~/.config/avui/<app>/`), `~/Library/Application Support/avui/<app>/`, `%APPDATA%\avui\<app>\` | new | ditto; note Windows config uses `%APPDATA%` (roaming) while state uses `%LOCALAPPDATA%` (local), matching platform convention |
| 30 | URI/address scheme | `avui://` control addresses | as-implemented | file 00 §1.3.3; frozen |

**Separator/case conventions** (derive any future name from these rules rather
than extending this table ad hoc): underscores inside C/C++ identifiers and
library basenames (`avui_core`); hyphens in executable, pkg-config, and
distribution-style names (`avui-run`, `avui-core.pc`); dots in schema IDs and
schema file names; no separator in the Python import name; PascalCase for
C#/Swift namespaces and modules (`Avui`); kebab-case for crates (`avui-sys`).

### 2. What each B05/B07 consumer takes from this table

- **B05** (C ABI/host/bindings/packaging): rows 4–14, 19–22 — the C ABI symbol
  and header spellings, `avui_c` facade and `avui-host`/`avui-reset`
  executable names, crate/module/package names, and the CMake package/export
  names its K1 packaging task must reuse rather than reinvent.
- **B07** (acceptance/docs/release): rows 1–3, 15–18, 23–24, 30 and §3 —
  distribution names for release qualification and documentation, the
  versioning policy that tells it when `0.0.0` may finally change, and the
  obligation to re-verify registry availability immediately before first
  publication (§5).

### 3. Versioning policy

1. **Artifact versions stay literal `0.0.0` until release qualification.** This
   covers `pyproject.toml` `version`, both CMake `project(... VERSION 0.0.0)`
   declarations, the `.pc` `Version:` field, and all future crate/npm-style
   package manifests. Nothing at `0.0.0` is published to a public registry.
2. **SemVer everywhere it applies** (AVUI-MAINT-001): Python distribution and
   C++ project versions are SemVer; breaking public-API changes are confined to
   major versions. Python follows PEP 440 spellings of SemVer.
3. **First qualified release is `1.0.0`** for both distributions, set by B07's
   release-qualification gate when the `core-1.0` applicability set passes local
   acceptance. `staged-1.0` features do not block 1.0.0; they ride subsequent
   1.x minor releases per the RAT staging. The spec document version
   (`1.0.0-draft.0`) is a document-control artifact (file 00 §1.3.3) and moves
   independently of artifact versions.
4. **C ABI versioning is independent of package versions:** the ABI major
   (packed `major<<16 | minor`, AVUI-ABI-009) starts at 1.0 at the first
   `avui_c` release and changes only per AVUI-ABI-009's parallel-surface rule.
5. **No `0.x` public releases.** If a pre-qualification artifact is ever needed
   for coordination, it is a locally built, never-published artifact carrying
   the `0.0.0` version. This keeps the published history starting at `1.0.0`
   and makes MAINT-001's "breaking changes confined to major versions" trivially
   true for the published lineage.
6. **Deprecation policy for any name below is AVUI-MAINT-002:** machine-readable
   deprecation code, a migration note naming the replacement, and removal no
   earlier than the next major version. Config-schema deprecations additionally
   follow the file 07 three-phase policy (AVUI-CFG-013).

### 4. Compatibility aliases and deprecation horizon

- **No rename is being made.** Nothing has ever been published under any of
  these names (the legacy AVUI 1.x / AVUI2 codebases were source-only), so this
  decision introduces names, it does not rename anything, and **no alias shim
  ships at 1.0.0**. The `compat` extra of Table 13.9 is a source-level
  migration adapter (file 15 Table 16.16), not a package alias.
- **Frozen-for-lifetime names** (changing any of these is a major-version event
  under MAINT-001/002, never a silent edit): Python import name `avui`; schema
  ID namespace `avui.*`; `avui://` scheme; `AVUI_` environment prefix; `AVUI::`
  CMake export namespace; `avui_` C symbol prefix; `AVUI` CMake package name.
- **Future rename mechanics, if one ever happens:** the old distribution
  becomes an empty shim package depending on the new one (PEP 508
  `Requires-Dist`, exact pin), carrying a `DeprecationWarning`-equivalent
  notice and a migration note; the shim ships for at least the remainder of the
  current major plus the whole next major cycle, and removal happens no earlier
  than the next major version (AVUI-MAINT-002). The import package and schema
  IDs are never renamed by a distribution shim.
- **Retired names** (`AVUI_RUNNER`) are recorded in row 25 and must not be
  reused for a different meaning.

### 5. Availability fallback rule (for B07's release phase)

Registry availability is point-in-time. If a target name is taken at first
publish, apply the pre-agreed fallback order instead of inventing a spelling:

| Surface | Primary | Fallback 1 | Fallback 2 |
|---|---|---|---|
| PyPI distribution | `avui` | `avui-tui` | `avui-py` |
| crates.io (safe wrapper) | `avui` | `avui-tui` | `avui-ffi` |
| NuGet | `Avui` | `Avui.Tui` | — |

The Python import package stays `avui` under every fallback (row 16). The
fallback distribution name is recorded in the release journal when used, and
`pip install <dist>[mcp]` remediation strings (AVUI-PY-024/025) must quote the
name actually published.

### 6. Alternatives considered and rejected

- **Force `avui3`** (the D-25 rejected alternative): rejected then and now —
  registry checks show `avui` itself is free, so a version-numbered name would
  needlessly break the frozen import name and read as a legacy-version label.
- **`avui2` / `avui3` distribution names**: rejected — they name the *legacy*
  codebases in the spec's own migration vocabulary (Table 16.16) and would
  permanently confuse migration documentation.
- **`avui-py` / `avui-cpp` as primary distribution names**: rejected as
  primary (kept as fallbacks) — the spec's own remediation text is
  `pip install <dist>[mcp]` with an unqualified dist, and dual-runtime users
  benefit from one obvious PyPI name; the `avui-cpp` spelling is retained for
  the C++ source-package project name (row 4) where it disambiguates the
  superproject.
- **`Avui::` or `avui::` CMake export namespace**: rejected — file 11 §12.1.2
  normatively fixes `AVUI::`/`find_package(AVUI CONFIG)`; the in-tree lowercase
  aliases stay build-tree-only conveniences (row 8).
- **Vanity domains for Go (e.g. `go.avui.dev`)**: rejected as a dependency —
  Go module paths must name a repository the project controls; the
  `github.com/avui-project/avui-go` path (organization verified free) carries
  no DNS obligation. A vanity path can be added later as a `//go` redirect
  without breaking the frozen import path prefix.
- **`avui.org` as project domain**: unavailable (DNS resolves to an unrelated
  site); recorded so nobody re-checks it optimistically. `avui.dev` had no DNS
  record at review time but is intentionally not relied on.

## Affected canonical requirement IDs

- **AVUI-MAINT-001/002** (SemVer; targeted deprecations): satisfied by §3/§4.
- **AVUI-MAINT-028** (OD-01 closure gate): this ADR is the closure evidence;
  the decision-log addendum per file 00 §1.2.3 completes it.
- **AVUI-DOC-008/009** (deliverable set; project name written "AVUI",
  naming-open clause): DOC-009's "MUST remain open" clause is superseded by
  this ADR's approval; see chapter-file edits below.
- **AVUI-DOC-014/015** (documentation set; API-reference-vs-surface
  agreement): consume the canonical table so documented names match shipped
  names.
- **AVUI-ABI-001/009/010** (bindings over the stable C ABI; ABI versioning;
  `avui_c` as canonical binding definition): rows 11–13, 19–22.
- **AVUI-CPP-002/006/007/008/010/013** (target decomposition, `avui_cli`
  executables, `avui_c` facade, CMake package config, source package,
  vcpkg/Conan manifests): rows 4–14.
- **AVUI-PY-003/023/024/025/027** (curated import surface; `avui` console
  script; extras remediation text; PEP 621 packaging): rows 15–18.
- **AVUI-REL-014** (terminal-reset tool path): row 13 reserves `avui-reset`.
- **AVUI-SER-009** (Table 14.3 default locations): row 27 restates, does not
  change, the normative state-path table.

## Affected chapter files (integration edits for the batch integrator / I00)

Normative chapters are deliberately **not** edited by this leaf task. On
approval, one change set must:

1. `docs/specs/00-governance.md` — append decision row `D-35` (per §1.2.3,
   referencing this ADR), annotate D-25's row `Applied in` to point at it, and
   rewrite §1.3.3 to state the adopted naming instead of "deferred pending
   review"; adjust AVUI-DOC-009's statement text accordingly.
2. `docs/specs/15-acceptance-roadmap-migration.md` — §16.5.2 Table 16.19: mark
   OD-01 **Closed** with this ADR as evidence; adjust the §16.5.2 narrative and
   the AVUI-MAINT-028 row/evidence.
3. `docs/specs/12-python-implementation.md` — §13.4.1: replace "Distribution
   names below are descriptive pending the D-25 naming review" with a citation
   of this ADR; no Table 13.9 row text changes (extras names already match).
4. `docs/specs/11-cpp-implementation.md` — §12.1.2/§12.3.1: add the frozen
   library-basename, `avui_c` header path (`avui/avui_c.h`), and soname
   constraint notes; cite this ADR.
5. `python/pyproject.toml` — remove the "provisional pending the availability
   review" comment on the package name (name is now canonical).
6. `docs/progress_matrix.md` — AVUI-MAINT-028 row: OD-01 closed by ADR-0005;
   artifact naming evidence.

## Migration impact

None on existing users or code: nothing has been published under any of these
names, the in-tree spellings already match the chosen values, and every
genuinely new name (`avui_c`, `avui-host`, `avui-reset`, bindings, cache/config
paths) has no existing consumer. Migrations from legacy AVUI/AVUI2 remain
source-level (file 15 Table 16.16) and are unaffected. The only behavioral
obligation this ADR creates is process-level: B07 must re-run the availability
checks of the evidence table above immediately before first publication and
apply the §5 fallback rule if any name was taken in the interim.

## Residual risks and follow-ups

- Availability is time-sensitive: `avui` could be registered by a third party
  before AVUI's first publish. Mitigation is the §5 fallback table, not
  pre-emptive squatting (which this task was instructed not to do).
- No trademark/USPTO-style search was performed (out of scope for a naming
  ADR in a code project; flagged for the release phase).
- The Go module path assumes a `github.com/avui-project` organization the
  project must actually create before any Go binding ships (B05 G1).
- `avui-reset`, the C# native-package pattern, and the cache/config path roots
  are **reserved, not implemented**; their owning batches (B05, B06/B07) must
  either implement them or leave them unadvertised, per capability truth.

## Acceptance record

```text
Decision ID: D4 (OD-01 distribution/public naming)
Proposal path/commit: docs/decisions/ADR-0005-od01-package-release-naming.md (branch swarm/b00-D4, commit 9c742d9)
Accepted outcome: ACCEPTED as proposed, with the integration edits of its "Affected chapter files" section applied at batch integration.
Owner/reviewer and date: batch coordinator accepting as owner proxy, 2026-09-03 (swarm pack 06-owner-decisions process; subject to owner ratification review at the B00 batch gate).
Normative chapters/tables changed: listed in "Affected chapter files" (applied by the batch integrator).
Schemas/catalogs/corpora changed: listed in "Affected chapter files" (applied by the batch integrator).
Compatibility/migration impact: as stated in the proposal's Compatibility/Migration sections.
Dependent tasks unblocked: B05 public ABI/package names; B07 consolidated docs/release
Rejected alternatives and why: as stated in the proposal's Alternatives section.
```
