## 8. Declarative YAML/JSON Schema and CLI

**Document control:** version `1.0.0-draft.1`; status: draft; master file `07-declarative-cli.md` of the 17-file Markdown master set; depends on files 02 (identity, `avui://` grammar, registered names), 03 (runtime lifecycle, scopes), 04 (style selectors, themes), 05 (widget catalog and registered type names), 06 (provider/command runtime semantics, binding declaration semantics, AVUI-CFG-001/002), and 08 (selector strings); feeds files 09 (agent-repl profile declaration), 10 (MCP/AHP enablement declarations), 11/12 (loader implementations), 13 (snapshot schema separation), 14 (trust-profile permission matrix), and 15 (conformance).

- **Last change:** 2026-09-01 — implementation reconciliation of worked examples and control-endpoint schema (see §8.7).
- **Change summary:** specified the data-model-first schema with the `avui.app/v1` normative skeleton and C++/Python loader parity; owned the top-level sections table, namespaced references, stable type names, the no-serialized-callables rule, versioning/migration/deprecation/unknown-key/extension policy; owned includes, interpolation, secret references, config packages, and reload semantics; owned the named profile table, the machine-readable profile capability matrix, schema-facing trust semantics, and the restricted/inspect-only default posture; owned the ten-stage validation pipeline, canonical normalization, `explain-layout`, and the machine-readable lint catalog; owned the stable-1.0 CLI command and flag tables, declarative MCP/AHP enablement keys, optional scaffolding, and the dual-serialization worked example. Revision pass 1: aligned the declarative spelling, provider kinds, scheduling units, parser/buffer/binding fields, and named `views` mapping with [file 06]; added `${cfg:}` interpolation with cycle rejection and reordered the validation pipeline accordingly; separated the tooling non-execution posture from the document trust stance; denied `shell: true` by default under `dashboard`; defined `command:` reference resolution order, `reload` control-endpoint addressing, and the single record/replay contract; and cleaned provenance and verification-method capitalization (details in §8.7).
- **Affected canonical requirement IDs:** AVUI-CFG-003…032, AVUI-CLI-001…015.
- **Reviewer / approver:** drafting stage / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter owns the declarative surface of AVUI: how an application is spelled in a file, how that file is composed, interpolated, validated, normalized, and versioned, which profiles and trust stances gate what it may declare, and how the standalone command-line interface drives all of it. The ownership boundary is explicit. Provider and command *runtime* semantics — execution forms, scheduling, parsing, `shell: true` handling, and the executable-artifact classification — belong to [file 06], which also owns AVUI-CFG-001 and AVUI-CFG-002; this chapter owns the declarative key spelling, schema shape, loader validation, profile selection, and CLI behavior, and continues the `AVUI-CFG` sequence at AVUI-CFG-003 [RAT §11]. MCP/AHP runtime semantics belong to [file 10]; this chapter owns only the declarative enablement keys and their validation posture [RAT §8]. Snapshot storage, atomic writes, and restore timing belong to [file 13]; this chapter owns config/snapshot separation at the schema level. The trust-profile permission matrix and threat model belong to [file 14]; this chapter states schema/runtime profile semantics and the default posture. Requirement tables use the five-field row format of [file 00, §1.1.4].

### 8.1 Data-Model-First Schema

#### 8.1.1 One model, two serializations

The declarative layer is defined data-model-first [SRC-C C-05, D-03, N-26; retained item 109]. There is exactly one abstract configuration data model — a typed tree of documents, sections, declarations, and references — owned by this chapter and realized identically in the C++17+ and Python 3.11+ loaders ([file 11], [file 12]). The normative JSON Schema, identifier `avui.app/v1`, is *generated* from that shared model; the schema document published by the `schema` command (§8.6.1) is derived, never hand-maintained, so the model and its validator cannot drift apart. This resolves the legacy split between the two inherited dialects — the class-based serialized-state form of [SRC-A §22] and the runner-config form of [SRC-B §9] — in favor of a single versioned document type.

YAML 1.2 and JSON are equal input serializations of the same model (AVUI-CFG-003). YAML is the ergonomic authoring format: comments, multi-line strings, and anchors make it the recommended hand-edited form. JSON is the machine and interop format: it is what `config normalize` emits by default, what tooling generates, and what crosses process boundaries. Because JSON is a subset of YAML 1.2, a conforming loader accepts either serialization through one front end, and the two serializations of one document are byte-different but model-identical, as the worked example of §8.6.5 demonstrates. YAML parsing is restricted to a safe loader over the YAML 1.2 core schema: no language-specific tags, no object construction, no arbitrary tag resolution that instantiates types [DS:CFG-020]. Custom tags are limited to the explicitly registered set of §8.3.1 — which for 1.0 contains exactly `!append` — each with a total, side-effect-free expansion.

Every configuration document carries a required `schema:` key whose value is the exact string `avui.app/v1` (AVUI-CFG-004). The field is mandatory and matched exactly: a missing, misspelled, or unrecognized identifier is a validation error, never an occasion for heuristic guessing in production [D01:CFG-001, D01:CFG-002]. Version negotiation between revisions of the schema is the migration mechanism of §8.2.4, not inference at load time.

#### 8.1.2 Cross-language loader parity

The C++ and Python loaders validate the same documents against the same generated schema and produce the same diagnostics for the same inputs (AVUI-CFG-006). Parity is enforced, not asserted: both implementations run one shared conformance corpus of valid and invalid documents — covering syntax errors, unknown keys, reference failures, profile denials, and interpolation faults — and must agree on accept/reject and on the stable diagnostic codes of §8.5. Where a genuinely platform-bound difference exists (for example, filesystem-permission checks that behave differently on Windows than on POSIX hosts), the difference is declared in the loader's machine-readable capability profile ([file 11], [file 12]; [SRC-C N-61] parity linkage) rather than discovered by users. A difference that is neither eliminated nor declared is a conformance failure handled by [file 15].

**Table 8.1 — Normative requirements: data-model-first schema and loader parity**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-003 | The declarative configuration MUST be defined data-model-first: one shared model MUST generate the normative JSON Schema `avui.app/v1`, and YAML 1.2 and JSON MUST be accepted as equal input serializations of that model, with YAML the ergonomic authoring format and JSON the machine/interop format. | Schema validation test (generation-diff check); Specification review | core-1.0 | retained item 109; [SRC-C C-05, D-03, N-26] |
| AVUI-CFG-004 | Every configuration document MUST carry a required `schema:` key equal to the exact string `avui.app/v1`; a missing or unrecognized identifier MUST be a validation error and MUST NOT trigger heuristic schema inference at load time. | Schema validation test (missing/wrong identifier corpus) | core-1.0 | retained item 109; D01:CFG-001, D01:CFG-002 |
| AVUI-CFG-005 | YAML input MUST be parsed with a safe loader restricted to the YAML 1.2 core schema plus the registered tag set of §8.3; loaders MUST NOT use language-native object-construction loaders or evaluate document content as code. | Unit or property test (hostile-YAML corpus); Specification review | core-1.0 | DS:CFG-020; [SRC-C §1.11] |
| AVUI-CFG-006 | The C++17+ and Python 3.11+ loaders MUST validate identically against the same generated schema over a shared conformance corpus, agreeing on accept/reject and on stable diagnostic codes; any residual platform-bound difference MUST be declared in the loader's machine-readable capability profile. | Conformance parity suite; Traceability-matrix audit | core-1.0 | [SRC-C N-26, N-61] |

### 8.2 Schema Structure and Composition

#### 8.2.1 Top-level sections and the normative skeleton

A configuration document is a single mapping whose top-level keys form a closed set (AVUI-CFG-007). Table 8.2 defines the sections; the normative skeleton in Schema 8.1 shows their spelling and order of significance. Sections are optional except `schema` and `application`; an empty section is equivalent to its absence.

**Table 8.2 — Top-level schema sections (`avui.app/v1`)**

| Section | Content | Owner of contained semantics |
|---|---|---|
| `schema` | The literal identifier `avui.app/v1`. | This chapter (AVUI-CFG-004). |
| `application` | Name, stable application ID, profile (§8.4), description, metadata. | This chapter; [file 02] for identity. |
| `imports` | Include and package import declarations (§8.3.1, §8.3.3). | This chapter. |
| `settings` | Process-level settings: target FPS, persistence policy, log path, color override, capability requests. | This chapter for keys; [file 03]/[file 04] for runtime effect. |
| `providers` | Named provider declarations: type, source, schedule, parser, merge, stale policy. | [file 06] for semantics; this chapter for spelling. |
| `models` | Named model declarations: type, bounds, stable keys. | [file 06]. |
| `transforms` | Named safe-transform declarations drawn from the restricted grammar of [file 06, §7.6.3]. | [file 06]. |
| `bindings` | Binding declarations: source path, target property, direction, transform chain, policies. | [file 06, §7.6.2]. |
| `commands` | Named command/action declarations referencing registered command names (§8.2.3). | [file 03]/[file 06]; key spelling here. |
| `keymaps` | Key bindings mapping chords to `command:` references and selectors. | [file 04] for dispatch; spelling here. |
| `themes` | Theme and style documents: palette, styles, style selectors. | [file 04]. |
| `views` | The widget tree(s): containers, widgets, slots, layout constraints. | [file 05] for the catalog; spelling here. |
| `persistence` | Opt-in snapshot field declarations; storage location override. | [file 13]; separation rule in §8.2.4. |
| `plugins` | Plugin selection: allowlisted names, version ranges, plugin paths. | [file 14] for security posture; [file 11]/[file 12] for loading. |
| `control` | Optional MCP/AHP enablement blocks (§8.6.3); disabled by default. | This chapter for keys; [file 10] for semantics. |

**Schema 8.1 — `avui.app/v1` normative skeleton (generated JSON Schema rendered as commented YAML; normative)**

```yaml
schema: avui.app/v1                 # required, exact match (AVUI-CFG-004)
application:                        # required
  name: string                      # display name
  id: string                        # stable reverse-domain identifier
  profile: core|dashboard|agent-repl|embedded-minimal|restricted|trusted
  version: string                   # optional; application SemVer, informational
imports:                            # optional; §8.3.1, §8.3.3
  - { from: relative-path|pkg:name@range, as: alias, ... }
settings:
  target_fps: int                 # semantics: file 04, §5.2.5
  persist: bool
  log: path
  colors: enum
  unknown_keys: error|warn
  capabilities: [string]
  agent_model:                    # agent/REPL default and restore schema; file 09, Table 10.10
    provider: provider:<name>      # required resolved provider reference
    parameters: { <name>: JSON }  # optional; at most 128 non-secret defaults
providers:  { <name>: { type: <provider-kind>, ... } }     # kinds per [file 06, Table 7.7]: static, callable, timer, file, command, command-stream, system, channel, combined, test; http and stream-socket only where the capability profile enables them
models:     { <name>: { type: <model-kind>, ... } }        # kinds per [file 06, Table 7.18]; optional key, columns, buffer: {capacity, eviction}
transforms: { <name>: { ... restricted grammar ... } }     # file 06, §7.6.3
bindings:   [ { id: string, source: ref, target: ref, ... } ]   # optional direction, transform, on_null, on_error, merge, stale_after, update, queue: {depth, overflow}, validate per [file 06, Schema 7.2 / Table 7.19]
commands:   { <name>: { command: command:<name>, args: {...}, capabilities?: [capability-id], agent?: { exposure: local|safe|provider, provider?: provider:<name> } } }   # requirements are additive across aliases; resolution order: §8.2.2; external exposure is explicit and defaults local
keymaps:    [ { key: chord, command: command:<name>, when: selector } ]
themes:     [ { name|path, styles: {...} } ]               # semantics: file 04
views:      { <view-name>: { children|slots: [ { type: <widget-kind>, id: string, ... } ] } }   # widget kinds per [file 05, Table 6.2]; named views mapping as in [file 06, §7.6.6]
persistence: { fields: [ { key, type, default, sensitivity } ], path?, max_size_bytes?, write_interval?, multi_instance?: disable|per-instance }
plugins:    [ { name, version: range, ... } ]              # path optional
control:    { mcp: { enabled: false }, ahp: { enabled: false } }   # §8.6.3
```

Each persistence `key` uses the spelling `<stable-id>.<field-key>`. Resolution
matches the longest stable ID present in the construction plan before the dot,
so IDs containing dots remain unambiguous; non-widget application objects such
as `layout.state` are resolved by their owning runtime service. The snapshot
stores the resolved stable ID and object-local field key separately, never the
dotted configuration spelling or a structural path (AVUI-SER-003).

#### 8.2.2 Tree composition and namespaced references

The widget tree is composed by `children` (ordered sequences under a container) or by named `slots` (a mapping from a container's declared slot names to subtrees), never by positional convention [retained item 113]. A container that declares slots rejects undeclared slot names at validation; a container without slots rejects the `slots` key. Cross-references between sections use namespaced reference strings with a closed prefix set (AVUI-CFG-009): `provider:`, `model:`, `widget:`, `command:`, `theme:`, and `transform:` [retained item 114]. The prefix selects the registry the remainder resolves against — for example `provider:host-metrics` names an entry of the `providers` section, and `command:refresh` names a command. References resolve after includes are expanded (§8.3.1), so a reference may point into an imported document through its namespace alias; dangling references are accumulated validation errors with source locations, not load-time crashes.

The `command:` prefix spans two candidate registries — the document's own `commands:` section and the registered framework/application command IDs of [file 04, §5.6] (for example `app.quit`, `table.sort`) — so one fixed resolution order applies (AVUI-CFG-009): a `command:` reference resolves first against the document's `commands:` section, including names imported under aliases, and only then against the registered framework/application command IDs. A document declaration whose name shadows a registered framework command ID produces a lint warning (§8.5.3), and a reference that resolves in neither registry is a dangling-reference error. The order is total, so `command:name` is never ambiguous.

A command alias is local-only unless it contains an explicit `agent` block. `agent: { exposure: safe }` admits `command.invoke` under a grant scoped to the public alias ID. `agent: { exposure: provider, provider: provider:<name> }` admits it under `provider.exec` scoped to that provider. `agent: { exposure: local }` is the explicit spelling of the default. Exposure belongs to the outer alias and is never inherited through a command-alias chain; the runtime rechecks it and provider liveness at execution as specified by [file 10, §11.3.2].

#### 8.2.3 Stable type names and the prohibition on serialized callables

Every declarable widget, provider, model, parser, transform, and command is named by a registered stable type name from the typed registries of [file 02]/[file 05] (AVUI-CFG-010) [retained item 112; D01:CFG-005]. Type names are specification-level identifiers such as `table` (widget, [file 05, Table 6.2]; model, [file 06, Table 7.18]) or `command` (provider kind, [file 06, Table 7.7]); they are deliberately independent of implementation class names, so renaming a C++ class or moving a Python module never breaks a configuration. In `type:` fields the bare registered kind is spelled (for example `type: command`), exactly as in the field model of [file 06, §7.6.6]; the namespaced prefixes of AVUI-CFG-009 apply to *references*, not to type declarations. The registries, not the document, define what a name means: a YAML type name never causes an arbitrary module import, and handler references of the legacy `module:function` form are recognized only inside `--plugin-path` directories per the plugin-security rule owned by [file 14] [DS:PLG-008; DS:SEC-013].

Declarative documents contain data, never behavior (AVUI-CFG-011): serialized callables, code strings evaluated at load time, and embedded scripts are prohibited in every section [retained item 115; D01:CFG-009]. Where the legacy formats attached behavior — an action, an event handler, a custom function — the declarative form references a registered command name through a `command:` reference, with arguments expressed as data. Custom behavior enters only through the plugin mechanism, which is explicit, allowlisted, and capability-checked before terminal mode.

#### 8.2.4 Versioning, migrations, deprecations, unknown keys, and extension namespaces

The schema version is carried by the `schema:` identifier; future revisions introduce `avui.app/v2` and so on, with the major version changing only for breaking changes (AVUI-CFG-012) [retained item 111]. Migrations are pure, versioned, total transformations from one schema version to the next, applied explicitly by `config migrate` (§8.6.1): a migration never runs silently inside `run`, never mutates its input file, and its failure preserves the original document byte-for-byte. Deprecations follow a three-phase policy (AVUI-CFG-013): a deprecated key remains functional, produces a lint warning (§8.5.3) naming its replacement and removal milestone, and is removed only at the next major schema version; removal candidates are listed in the published schema document so editor tooling can warn before a loader ever rejects the key.

Unknown keys are errors by default (AVUI-CFG-014): the validator reports the key, its source location, and a "did you mean" edit-distance suggestion against the known keys of the enclosing section [DS:CFG-031]. A per-document policy knob, `settings.unknown_keys: error|warn`, relaxes the default to accumulated warnings for forward-compatible authoring, but the strict default is what CI validation and `config migrate` apply. Extension namespaces (AVUI-CFG-015) are the controlled exception: any key beginning with `x-` (for example `x-acme-runbooks:`) is reserved for application- or vendor-defined content, is never rejected as unknown, is ignored by the framework beyond redaction-aware normalization, and is preserved verbatim by `config normalize` so extensions survive round trips.

Finally, configuration and snapshots are separate schema families (AVUI-CFG-032): `avui.app/v1` documents describe what an application *is*, while machine state is stored under `avui.snapshot/v1`, which is JSON-only because snapshots are machine state, not authoring documents [RAT §8; retained item 120]. A configuration document declares opt-in persistence fields under `persistence:` but never embeds snapshot values; storage, atomic writes, and restore timing are owned by [file 13].

**Table 8.3 — Normative requirements: structure, composition, and versioning**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-007 | The top-level sections of an `avui.app/v1` document MUST be exactly the closed set of Table 8.2; `schema` and `application` MUST be present and all other sections MUST be optional. | Schema validation test (section corpus) | core-1.0 | retained item 110; [SRC-A §22.2]; [SRC-B §9.2] |
| AVUI-CFG-008 | Widget trees MUST be composed by `children` sequences or named `slots` mappings; undeclared slot names on a container, and `slots` on a container that declares none, MUST be validation errors. | Schema validation test | core-1.0 | retained item 113 |
| AVUI-CFG-009 | Cross-section references MUST use the closed namespaced-reference set `provider:`, `model:`, `widget:`, `command:`, `theme:`, `transform:`; references MUST resolve after include expansion, and dangling references MUST be accumulated validation errors with source locations. | Schema validation test (dangling-reference corpus) | core-1.0 | retained item 114 |
| AVUI-CFG-010 | All declarable types MUST be named by registered stable type names independent of implementation class names; a type name in a document MUST NOT cause an arbitrary module import. | Schema validation test; Specification review (registry lint) | core-1.0 | retained item 112; D01:CFG-005; DS:PLG-008 |
| AVUI-CFG-011 | Configuration documents MUST NOT contain serialized callables, code strings evaluated at load time, or embedded scripts; declarative actions MUST reference registered command names only, with arguments expressed as data. | Schema validation test (hostile-behavior corpus); Specification review | core-1.0 | retained item 115; D01:CFG-009 |
| AVUI-CFG-012 | Schema revisions MUST be identified by the `schema:` version string; migrations between versions MUST be pure, total, explicitly invoked transformations that never mutate the input document and whose failure preserves the original byte-for-byte. | Unit or property test (migration round-trip and failure-injection) | core-1.0 | retained item 111; [SRC-A §22.10] |
| AVUI-CFG-013 | Deprecated keys MUST remain functional for their major version, MUST emit a lint warning naming replacement and removal milestone, and MUST be removed only at a major schema revision with advance publication in the schema document. | Specification review; Schema validation test (deprecation fixtures) | staged-1.0 | retained item 111; [SRC-B §16.2] |
| AVUI-CFG-014 | Unknown keys MUST be validation errors by default, reported with source location and an edit-distance "did you mean" suggestion; the relaxation policy MUST be limited to the explicit `settings.unknown_keys: warn` knob and MUST NOT apply inside `config migrate` or CI validation. | Schema validation test (suggestion-quality corpus) | core-1.0 | retained item 111; DS:CFG-031; [SRC-A §22.6] |
| AVUI-CFG-015 | Keys beginning with `x-` MUST constitute the extension namespace: never rejected as unknown, ignored by the framework beyond redaction-aware normalization, and preserved verbatim by `config normalize`. | Unit or property test (extension round-trip) | core-1.0 | retained item 111 |
| AVUI-CFG-032 | Configuration (`avui.app/v1`) and snapshots (`avui.snapshot/v1`) MUST be separate schema families; snapshots MUST be JSON-only, and a configuration document MUST declare persistence fields opt-in under `persistence:` while never embedding snapshot values. | Schema validation test; Specification review | core-1.0 | retained item 120; [RAT §8] |

### 8.3 Includes, Interpolation, and Packages

#### 8.3.1 Includes and imports

Large applications are assembled from multiple documents through the `imports` section [retained item 116]. An import names a *root* — a path relative to the importing document, or a package import name of §8.3.3 — and optionally an `as:` alias that namespaces everything the imported document contributes. Four properties are normative (AVUI-CFG-016). First, *cycle detection*: the include graph is resolved as a DAG, and a cycle is a validation error that reports the full include chain as a path of source locations, not a bare "cycle detected" message. Second, *namespaces and aliases*: names contributed by an imported document are visible to the importer as `alias/name` in reference strings, so two imports of the same package under different aliases cannot collide. Third, *provenance*: every expanded node records the file, line, and column it originated from, and diagnostics, the inspector, and `explain-layout` (§8.5.2) report provenance through the expansion — an error in an included file points at the included file, with the import chain attached. Fourth, *bounded expansion*: include depth, total expanded nodes, and total expanded bytes are each capped (default ceiling 32 levels, 100,000 nodes, 16 MiB; overridable only downward in restricted posture), so a hostile or pathological include graph cannot exhaust memory before validation begins.

Network imports are disabled by default (AVUI-CFG-017): only `file:` roots resolve unless the user explicitly grants a network capability in a trusted profile, and even then fetches are pinned, cached, and recorded in the lockfile of §8.3.3. Substitution across import boundaries is typed (AVUI-CFG-018): mappings deep-merge key by key, sequences replace wholesale unless the registered `!append` tag requests concatenation, and scalars replace; a type mismatch between base and overlay (for example merging a sequence into a mapping) is a validation error naming both source locations. The registered custom YAML tag set referenced by AVUI-CFG-005 is closed and, for 1.0, contains exactly `!append`; any other local tag is a stage-1 syntax error. These rules make overlay order — and therefore the final document — deterministic and reviewable.

#### 8.3.2 Interpolation and secret references

Interpolation is explicit, delimited, and side-effect-free (AVUI-CFG-019) [retained item 117]. Five source forms exist, all spelled as `${source:…}` substitutions evaluated at stage 4 of the pipeline — after include expansion (stage 3) and before structural/schema validation (stage 5) (Table 8.4; pipeline order in Table 8.8).

**Table 8.4 — Interpolation source forms**

| Form | Source | Resolution rule |
|---|---|---|
| `${env:NAME}` | Process environment | Fails validation if unset and no `:-default` is given; the default is part of the document. |
| `${file:path}` | A UTF-8 text file relative to the document | Bounded (default 64 KiB); path traversal outside configurable roots is an error. |
| `${arg:name}` | CLI `--set name=value` (§8.6.2) | Fails validation if the argument was not supplied and no default is given. |
| `${cfg:path}` | Another node of the same (fully include-expanded) document, addressed by object path | References form a DAG: a `${cfg:}` cycle is a validation error reporting the full reference chain; the referenced node is substituted before schema validation. |
| `${secret:provider/path}` | A configured secret provider | Resolved at run time through the secrets integration point; never expanded into any persisted form. |

Substitutions are typed: a whole-scalar `${…}` substitution preserves the source's type (an environment value remains a string; a `--set` value may be parsed as a scalar of the target's declared type), while a substitution embedded in a longer string always produces a string. There is no recursive interpolation inside interpolated values.

Secrets are references, not values (AVUI-CFG-020): the `${secret:…}` form is the only sanctioned way to name a credential, and the declarative layer stores and passes the *reference*, resolving it only at the point of use through the injected secret provider [retained item 117; [SRC-C N-38] cross-reference]. The normative redaction policy itself — where redaction applies across snapshots, logs, inspector, errors, and crash reports — is owned by [file 14]; at the schema level this chapter fixes the two rules the loader can guarantee by construction: a resolved secret value never appears in `config normalize` output, `inspect` output, diagnostics, or logs, and a document that spells a credential inline where a `${secret:…}` reference is expected receives a lint warning (§8.5.3, `AVL-SECRET-INLINE`).

#### 8.3.3 Config packages

Config packages make reusable layout and component libraries shareable [SRC-C N-30]. A package is a directory or archive with a manifest (`avui.pkg/v1`: semantic package name, SemVer version, declared parameters with types and defaults, declared slots, and the entry document), imported by semantic name with a version range — for example `{ from: "pkg:avui-charts@^1.4", as: charts }` (AVUI-CFG-021). Importing a package instantiates its entry document with the importer's parameter bindings; the package's declared slots are the only points at which the importer may inject content, which keeps package internals free to change within a major version. Resolution is deterministic: an `avui.lock.json` lockfile records the exact resolved versions and content digests of every package in the import graph, `validate` verifies the lockfile against the declared ranges, and a lockfile mismatch is a validation error listing the drifted packages. Package discovery follows the same controlled rules as plugins — configured roots and allowlists, never ambient search paths — and a package's documents are validated with the same pipeline and trust posture as any other included file.

#### 8.3.4 Reload semantics

Reload is split into two mechanisms with different safety envelopes [RAT §8]. *Live hot reload* is limited to theme/style documents in 1.0 (AVUI-CFG-022): a watcher on theme files may re-validate and re-apply styling without restarting, because theme documents are pure data over the style-selector surface of [file 04, §5.5.1] and cannot change the widget graph, provider set, or command wiring. A failed hot-reload validation leaves the previous theme in force and reports the error through diagnostics; it never tears down the running UI.

All broader configuration change goes through the explicit `reload` command (AVUI-CFG-023; CLI surface in §8.6.1): the new document is loaded and passed through the complete validation pipeline of §8.5.1 *before* anything is applied, the diff against the running configuration is computed, and changes that require graph reconstruction — adding or removing views, reparenting containers, changing provider identities, or altering binding topology — may be rejected with a diagnostic that names the rejected changes and advises restart. Changes within the validated envelope (settings, keymaps, provider schedules, theme references, scalar widget properties) are applied atomically: either the whole validated delta takes effect on one runtime-queue transaction or none does.

**Table 8.5 — Normative requirements: includes, interpolation, packages, and reload**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-016 | Includes MUST resolve as a DAG with cycle detection reporting the full include chain; imported names MUST be namespaced by alias; every expanded node MUST carry file/line/column provenance; and expansion MUST be bounded by configurable depth, node-count, and byte ceilings with the registered defaults of §8.3.1. | Unit or property test (cycle and explosion corpora); Complexity or resource-bound analysis | core-1.0 | retained item 116; [SRC-A §22.7] |
| AVUI-CFG-017 | Network imports MUST be disabled by default; when enabled under a trusted profile, fetches MUST be pinned, cached, and recorded in the lockfile. | Acceptance scenario run (offline default); Specification review | core-1.0 | retained item 116; D-20 |
| AVUI-CFG-018 | Import overlays MUST use typed substitution: mappings deep-merge, sequences replace unless tagged `!append`, scalars replace, and a type mismatch between base and overlay MUST be a validation error naming both source locations. | Unit or property test (merge matrix) | core-1.0 | retained item 116; [SRC-A §22.7] |
| AVUI-CFG-019 | Interpolation MUST be limited to the explicit `${env:}`, `${file:}`, `${arg:}`, `${cfg:}`, and `${secret:}` forms with the resolution rules of §8.3.2; interpolation MUST run after include expansion and before structural/schema validation per the pipeline order of Table 8.8; `${cfg:}` references MUST form a DAG with cycles rejected as validation errors; substitutions MUST be typed, bounded, and non-recursive, and unresolved sources without defaults MUST be validation errors. | Schema validation test (interpolation corpus) | core-1.0 | retained item 117; DS:CFG-030 |
| AVUI-CFG-020 | Secrets MUST be declared only as `${secret:provider/path}` references resolved at point of use; a resolved secret value MUST NOT appear in normalized output, inspection output, diagnostics, snapshots, or logs. | Soak, fuzz, or failure-injection run (redaction sweep); Specification review | core-1.0 | retained item 117; [SRC-C N-38] |
| AVUI-CFG-021 | Config packages MUST be imported by semantic name with a SemVer range, declared parameters, and declared slots; resolution MUST be recorded deterministically in a lockfile, and a lockfile/range mismatch MUST be a validation error listing the drifted packages. | Unit or property test (resolution fixtures); Acceptance scenario run (lockfile drift) | staged-1.0 | [SRC-C N-30] |
| AVUI-CFG-022 | Live hot reload in 1.0 MUST be limited to theme/style documents; a failed hot-reload validation MUST leave the previous theme in force and MUST NOT tear down the running UI. | Acceptance scenario run (invalid theme during watch); Soak, fuzz, or failure-injection run | core-1.0 | [RAT §8] |
| AVUI-CFG-023 | Non-theme configuration changes MUST be applied only through the explicit validated `reload` command: the new document MUST pass the complete validation pipeline before application, the applied delta MUST be atomic on one runtime-queue transaction, and changes requiring graph reconstruction MAY be rejected with a diagnostic naming the rejected changes. | Acceptance scenario run (reload accept/reject matrix); Unit or property test (atomicity) | core-1.0 | retained item 119; [RAT §8] |

### 8.4 Profiles and Trust Posture

#### 8.4.1 The named profiles

Profiles are named, closed bundles that define which widgets, providers, capabilities, and defaults a configuration may use [SRC-C N-27]. A document selects one profile in `application.profile`; the profile gates both schema validation (declaring an unavailable widget type is a validation error, not a runtime surprise) and runtime authority. Table 8.6 defines the six named profiles.

**Table 8.6 — Named schema/runtime profiles**

| Profile | Purpose | Widgets | Providers | Capabilities and defaults |
|---|---|---|---|---|
| `core` | Minimal baseline applications | Baseline `core-1.0` widget set ([file 05]) | Built-in pull/push providers; command providers in argv form only | No network, no plugins by default; persistence opt-in |
| `dashboard` | Multi-source monitoring dashboards | `core` plus staged data widgets (Table, TreeView, StatusBar/Notifications) | `core` plus scheduled command providers, bounded streams | Adds scheduling defaults; `shell: true` denied by default (Schema 8.2); escalation only through an explicit trusted-profile capability grant |
| `agent-repl` | Agent harness and REPL surfaces ([file 09]) | `dashboard` plus streaming/selection-set consumers | `dashboard` plus channel/streaming providers with bounded buffers | Declares the agent-session defaults of [file 09]; `staged-1.0` |
| `embedded-minimal` | Constrained embedding and minimal builds | Baseline set, single theme | Built-in providers only | No plugins, no packages, no network imports, no control plane; smallest validatable subset |
| `restricted` | Untrusted or unknown documents | Baseline set, presentation only | Built-ins and allowlisted providers only; no process execution by default | No shell, no network, no plugins; see §8.4.2 |
| `trusted` | Explicitly trusted documents | Full registered catalog | All provider forms | Executes only the explicit capability grants of the capability matrix (Schema 8.2) |

The profile contract is machine-readable, not prose-only (AVUI-CFG-024). Each profile is described by an entry in the *profile capability matrix* — a generated document, identifier `avui.profiles/v1`, published alongside the schema by the `schema` command — so tooling, editors, and the conformance suite of [file 15] consume the same definitions the loaders enforce.

**Schema 8.2 — Profile capability matrix (`avui.profiles/v1`, excerpt; normative shape)**

```yaml
schema: avui.profiles/v1
profiles:
  dashboard:
    extends: core
    widgets: { allow: [baseline, table, tree-view, status-bar, notifications] }
    providers:
      allow: [timer, command, command-stream, channel, file]
      command: { argv_only: true, shell: denied }
      command-stream: { argv_only: true, shell: denied }
    capabilities: { network.http: denied, process.execute: allowlisted, secrets.read: granted }
    defaults: { target_fps: 30, unknown_keys: error }
  trusted:
    extends: dashboard
    capabilities: { <name>: granted|denied|allowlisted }   # explicit grants only; no wildcard
  # core, agent-repl, embedded-minimal, restricted elided; full matrix is generated and published
```

Three properties of the matrix are normative: profiles form a single-inheritance `extends` chain rooted at `embedded-minimal`-compatible subsets; every entry resolves to `granted`, `denied`, or `allowlisted` with no ambient wildcard grant; and the runtime permission decisions that consume these grants — the permission matrix and threat model — are owned by [file 14], which reads this matrix rather than restating it.

#### 8.4.2 Trust semantics

Trust is a stance applied to a document, layered on the profile [SRC-C C-12]. Three stances are precise and closed (AVUI-CFG-025). *Inspect-only* permits no execution at all: the document is parsed, validated, normalized, and its layout explained, but no provider runs, no command executes, and no plugin loads. *Restricted* permits built-in and allowlisted providers and forbids shell execution: the `restricted` profile encodes this stance as a preset, `shell: true` is rejected outright under it per AVUI-CFG-002 [file 06], and network and plugin sections are validation errors. *Trusted* permits exactly the explicit capability grants declared through the matrix; trust is not a synonym for omnipotence, and an undeclared capability is denied.

Two postures must not be conflated. The *tooling non-execution posture* is a property of the CLI tool itself: `validate`, `inspect`, and `explain-layout` never execute anything the document declares — no provider command is spawned, no provider runs, no plugin loads, and no control-plane transport is started — whatever the document's profile or trust grants say (AVUI-CFG-028). The *document trust stance* is the stance under which the document's declarations are evaluated and, for `run`, eventually executed: it is determined by the selected profile (`application.profile`, `--profile`) and the trust grants of §8.4.3. Validation therefore judges stance-gated declarations — including the control-plane enablement of §8.6.3 — against the document's selected profile and stance, not against the tooling non-execution posture: `validate` can accept a document whose selected `trusted` or control-plane-admitting profile explicitly enables MCP/AHP, without any adapter ever starting.

One rule sits above the stances and is repeated here because the schema layer enforces its marking: any configuration that declares commands or command providers is an *executable artifact*, even in restricted mode (AVUI-CFG-001, owned by [file 06]). The schema-facing consequence owned by this chapter is that loaders and validators classify and report such documents as executable at validation time — surfacing the classification in `validate` output and in the trust-grant prompt of §8.4.3 — independent of the active profile.

#### 8.4.3 Default posture

Unknown declarative files run in restricted or inspect-only posture unless the user explicitly grants trust [SRC-C D-20]. Concretely (AVUI-CFG-026): a document loaded without an explicit `--trust` grant or a recorded trust decision starts at inspect-only for tooling commands and at the `restricted` profile for `run`, whatever `application.profile` declares; elevating to the declared profile requires an explicit, attributable grant (a CLI flag such as `--trust`, or a recorded per-file trust decision), and the grant is displayed with the executable-artifact classification of §8.4.2 before any execution. Consistent with the legacy host-hygiene rule [DS:SEC-001], the loader additionally warns when a configuration file is group- or world-writable or not owned by the invoking user, because trusting a file others can edit is not a meaningful grant.

**Table 8.7 — Normative requirements: profiles and trust posture**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-024 | The named profiles MUST be exactly the six of Table 8.6; each profile's widget/provider/capability/defaults contract MUST be published in the machine-readable profile capability matrix `avui.profiles/v1` with single-inheritance `extends` and no ambient wildcard grants; declaring content unavailable in the active profile MUST be a validation error. | Profile conformance test; Schema validation test (profile-denial corpus) | core-1.0 | [SRC-C N-27] |
| AVUI-CFG-025 | Trust stances MUST be exactly inspect-only (no execution), restricted (built-ins and allowlisted providers, no shell, no network, no plugins), and trusted (explicit capability grants only); `validate`, `inspect`, and `explain-layout` MUST execute nothing the document declares, regardless of profile or trust grant, while evaluating stance-gated declarations against the document's selected profile and trust stance per §8.4.2. | Acceptance scenario run (stance matrix); Threat-model or risk analysis | core-1.0 | [SRC-C C-12]; DS:SEC-001 cross-reference |
| AVUI-CFG-026 | A document without an explicit, attributable trust grant MUST load under inspect-only for tooling commands and under the `restricted` profile for `run`, regardless of its declared profile; elevation MUST require an explicit grant displayed together with the document's executable-artifact classification, and the loader MUST warn when the file is group/world-writable or not owned by the invoker. | Acceptance scenario run (unknown-file posture); Unit or property test (permission warning) | core-1.0 | [SRC-C D-20, C-12]; DS:SEC-001 |

### 8.5 Validation, Normalization, and Lint

#### 8.5.1 The validation pipeline

Validation is a fixed ten-stage pipeline (AVUI-CFG-027), executed in order, extending the legacy pipeline and made normative here [retained item 118; [SRC-A §22.11]]: the interpolation stage (stage 4) is a designed addition to the inherited pipeline, not a stage inherited verbatim. Every stage may contribute diagnostics; errors are *accumulated* rather than fail-fast wherever the document remains parseable, so one `validate` run reports the complete defect set. Every diagnostic carries a stable code, severity, message, the file/line/column source location and object path of the offending node, and — where a mechanical fix exists — a suggestion, in the format exemplified by the legacy error renderer (value, caret, suggestion) [DS:CFG-030].

**Table 8.8 — Validation pipeline stages**

| # | Stage | Function | Example diagnostics |
|---|---|---|---|
| 1 | Syntax | YAML/JSON well-formedness, safe-loader tag set | Unterminated scalar; disallowed tag |
| 2 | Schema version | `schema:` identifier presence and exact match | Missing `schema:`; unknown identifier |
| 3 | Includes | Import graph resolution: cycles, bounds, provenance, typed merges | Cycle chain; expansion ceiling exceeded |
| 4 | Interpolation | `${…}` resolution over the expanded document, `${cfg:}` DAG/cycle check, secret-reference marking | Unset `${env:}`; `${cfg:}` reference cycle; traversal outside roots |
| 5 | Structural | Generated JSON Schema validation of the interpolated document: types, required keys, enums, unknown keys | Type mismatch; unknown key + "did you mean" |
| 6 | Registry | Type names, profiles, and plugin names resolve against typed registries | Unregistered widget type in profile |
| 7 | References | Namespaced references resolve; slots and children well-formed | Dangling `provider:` reference |
| 8 | Semantic | Cross-node rules: duplicate hotkeys, focusable-widget presence, stale-policy pairing (lint catalog, §8.5.3) | Duplicate hotkey across keymaps |
| 9 | Security/capability | Trust stance, profile gates, capability requests, executable-artifact marking, path hygiene | `shell: true` under `--no-shell`; world-writable file |
| 10 | Construction plan / post-build invariants | The build plan is computed and invariants checked without touching the terminal | Unreachable widget; focus cycle with no entry |

The ordering includes (stage 3) → interpolation (stage 4) → structural/schema validation (stage 5) is normative: interpolation operates on the fully expanded document, and the schema validates the substituted result (AVUI-CFG-019); semantic, security/capability, and post-build stages then follow in that order.

Stage 10 is what makes validation total: the loader proves it can construct the application — including post-build invariants such as focus reachability and binding acyclicity — entirely off-terminal (AVUI-CFG-028) [DS:CFG-050]. No stage performs terminal I/O, spawns providers, or loads plugins beyond version-range metadata checks, so `validate` is safe to run on hostile documents under the non-executing tooling posture of §8.4.2.

#### 8.5.2 Canonical normalization and explain-layout

`config normalize` produces the canonical form of a document (AVUI-CFG-029) [retained item 119]: includes expanded with provenance annotations stripped, interpolation applied to non-secret sources (secret references preserved as references), keys ordered deterministically, defaults made explicit, formatting regenerated, and `x-` extension keys preserved verbatim per AVUI-CFG-015. Normalization is deterministic — the same model always produces byte-identical output — which is what makes it the substrate for review, diff, and migration: `config migrate` is specified as normalize → transform → normalize, and two serializations of one document (YAML and JSON) normalize to equal models, as §8.6.5 shows. Secrets never appear in normalized output (AVUI-CFG-020), so the canonical form is always safe to paste into a bug report.

`explain-layout` renders the layout derivation of a document or running view in two equivalent forms (AVUI-CFG-030) [SRC-C N-28]: a human table and a `--format json` derivation tree. For each laid-out widget both forms report the same five fields — requested constraints, measure result, arrange rect, overflow decision, and source line (with include provenance) — so a reviewer can answer "why is this widget this size" from the file alone, and a test harness can assert on the JSON form. The layout semantics being explained (constraint solving, measure/arrange, overflow policy) are owned by [file 04]; this command owns only the derivation-report format.

#### 8.5.3 The lint catalog

Beyond hard errors, the validator emits semantic warnings from a closed, machine-readable lint catalog (AVUI-CFG-031), published by `schema lint-catalog` as `avui.lints/v1` [SRC-C N-29]. Each warning has a stable identifier, default severity, message template with interpolation slots, and remediation text; severities are `info`, `warning`, and `error-leaning` (a warning that becomes an error under `--strict`). Schema 8.3 gives the normative catalog entries for 1.0.

**Schema 8.3 — Lint warning catalog (`avui.lints/v1`, normative entries)**

```yaml
schema: avui.lints/v1
lints:
  - { id: AVL-PROVIDER-UNUSED, severity: warning,
      message: "provider '{name}' is declared but no binding references it",
      remediation: "bind it, or remove the declaration" }
  - { id: AVL-WIDGET-UNREACHABLE, severity: warning,
      message: "widget '{id}' is not reachable from any view root",
      remediation: "attach it to a container/slot or remove it" }
  - { id: AVL-HOTKEY-DUPLICATE, severity: error-leaning,
      message: "key '{chord}' is bound by both '{a}' and '{b}' in overlapping scope",
      remediation: "rebind one, or narrow its 'when' selector" }
  - { id: AVL-FOCUS-NONE, severity: error-leaning,
      message: "view '{view}' contains no focusable widget",
      remediation: "add a focusable widget or set an explicit focus target" }
  - { id: AVL-COMMAND-NO-HANDLER, severity: warning,
      message: "command '{name}' is declared but no registered handler exists",
      remediation: "register a handler or reference a registered command:" }
  - { id: AVL-PROVIDER-NO-STALE-POLICY, severity: info,
      message: "provider '{name}' has no stale_after policy; bound widgets cannot show staleness",
      remediation: "set stale_after per [file 06]" }
  - { id: AVL-COMMAND-SHELL, severity: warning,
      message: "command source '{name}' declares shell: true; document is an executable artifact",
      remediation: "prefer argv form; see AVUI-CFG-001/002" }
  - { id: AVL-TABLE-NO-KEY, severity: warning,
      message: "table '{id}' binds a model without a stable row key",
      remediation: "declare key: on the model to preserve selection across updates" }
  - { id: AVL-SECRET-INLINE, severity: warning,
      message: "'{path}' looks like an inline credential",
      remediation: "replace with a ${secret:provider/path} reference" }
```

The catalog is closed and versioned with the schema: new warnings are added only with a schema revision, never removed (identifiers are tombstoned), and suppression is per-identifier at a documented location (`settings.lint.disable: [AVL-…]`), never by message-text matching.

**Table 8.9 — Normative requirements: validation, normalization, and lint**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CFG-027 | Validation MUST execute the ten-stage pipeline of Table 8.8 in order — include expansion, then interpolation, then structural/schema validation, then the registry, reference, semantic, security/capability, and post-build stages; diagnostics MUST be accumulated wherever the document remains parseable, and every diagnostic MUST carry a stable code, severity, message, file/line/column source location, object path, and — where mechanical — a suggestion. | Schema validation test (diagnostic-corpus parity); Conformance parity suite | core-1.0 | retained item 118; [SRC-A §22.11]; DS:CFG-030 |
| AVUI-CFG-028 | All validation and construction-plan stages MUST complete without terminal I/O, provider execution, or plugin loading, so `validate` is safe on hostile documents under the non-executing tooling posture of §8.4.2, whatever profile or trust stance the document selects. | Acceptance scenario run (hostile manifest validation); Specification review | core-1.0 | DS:CFG-050; retained item 118 |
| AVUI-CFG-029 | `config normalize` MUST emit a deterministic canonical form: includes expanded, non-secret interpolation applied, keys deterministically ordered, defaults explicit, `x-` keys preserved, and byte-identical output for equal models; secret references MUST remain unexpanded. | Unit or property test (normalization idempotence and determinism) | core-1.0 | retained item 119 |
| AVUI-CFG-030 | `explain-layout` MUST report, per laid-out widget, requested constraints, measure result, arrange rect, overflow decision, and source line with include provenance, in both a human table form and a `--format json` derivation form carrying identical fields. | Acceptance scenario run; Unit or property test (form equivalence) | core-1.0 | [SRC-C N-28] |
| AVUI-CFG-031 | Semantic warnings MUST come from the closed, machine-readable lint catalog `avui.lints/v1` (Schema 8.3) with stable tombstoned identifiers, default severities, message templates, and remediations; suppression MUST be per-identifier at a documented location and MUST NOT match message text. | Schema validation test (catalog schema); Specification review | core-1.0 | [SRC-C N-29] |

### 8.6 Command-Line Interface

#### 8.6.1 The command table

The standalone CLI, invoked as `avui`, exposes a closed command set with explicit release staging (AVUI-CLI-001) [retained item 123; [RAT §9]]. Table 8.10 is normative for stable 1.0; the two optional tooling commands are `optional-capability` and their absence is never a conformance failure.

**Table 8.10 — CLI command table**

| Command | Function | Release staging | `--format json` |
|---|---|---|---|
| `avui run <config>` | Validate (full pipeline), then build and enter the terminal UI; refuses to start on any validation error | stable-1.0 | startup report only |
| `avui validate <config>` (alias `check`) | Run the pipeline of §8.5.1 off-terminal under the non-executing tooling posture of §8.4.2; exit 0 clean, 1 validation errors, 2 usage/I-O faults | stable-1.0 | required |
| `avui config normalize <config>` | Emit the canonical form of §8.5.2 to stdout or `--out` | stable-1.0 | JSON is the default output |
| `avui config migrate <config> --to <version>` | Apply the versioned migrations of §8.2.4; writes a new file, never mutates input | stable-1.0 | required (migration report) |
| `avui reload <config>` | Validate the new document (full pipeline, before any transmission), then emit a `config.reload` request ([file 10, Table 11.5]) to a running instance through an explicitly configured control endpoint (`--control ADDRESS` or the `endpoint.path` of the instance's `avui.instance/v1` state record, [file 13]); never discovers instances ambiently; the instance computes and classifies the delta and reports accepted and rejected changes separately. Exit codes: 0 applied; 1 local validation failure or rejected delta (instance unmodified); 2 usage/environment fault (missing document argument, no reachable endpoint, connection refused/lost, malformed or unsupported-version response, transport timeout, cancellation) | stable-1.0 | required (delta report) |
| `avui inspect <config>` | Dump the resolved document: sections, references, provenance, provider/binding graph, profile and trust classification | stable-1.0 | required |
| `avui explain-layout <config> [--widget sel]` | Emit the layout derivation of §8.5.2 as a human table | stable-1.0 | required |
| `avui doctor` | Diagnose the environment: terminal capabilities, backend availability, permissions of config/state paths, plugin-path hygiene, secret-provider reachability | stable-1.0 | required |
| `avui record <config> PATH` | Run `<config>` while recording the display-list stream to PATH; exactly equivalent to `avui run <config> --record PATH` (format and metadata header owned by [file 13]) | stable-1.0 | required (recording metadata) |
| `avui replay PATH` | Replay a recorded display-list stream headless or on-terminal, without live sources; exactly equivalent to `avui run --replay PATH` | stable-1.0 | required (replay metadata) |
| `avui version` | Print tool, schema, profile-matrix, lint-catalog, and ABI versions | stable-1.0 | required |
| `avui schema [--kind app\|profiles\|lints]` | Emit the generated JSON Schema, profile capability matrix, or lint catalog | stable-1.0 | JSON is the output |
| `avui theme preview <theme>` | Render a theme against a fixed widget gallery off-config | optional-capability | optional |
| `avui new app\|widget\|provider\|theme` | Generate skeletons (§8.6.4) | optional-capability | optional |

Four cross-cutting rules apply. First, every command that loads a document runs the full validation pipeline before acting, so there is no unvalidated execution path (AVUI-CLI-002). Second, exit codes are part of the contract: 0 success, 1 content failures (validation errors, rejected reloads), 2 usage and environment faults; scripts can rely on them (AVUI-CLI-003). Third, `record`/`replay` operate on the display-list stream so a rendering bug can be shipped as a recording that reproduces the frame exactly without the reporter's data sources, network, or machine (AVUI-CLI-010) [DS:CFG-040]. Their contract is singular: `avui record <config> PATH` is defined as exactly `avui run <config> --record PATH`, and `avui replay PATH` as exactly `avui run --replay PATH` with no document loaded; mixing the positional and flag spellings in one invocation is a usage error (exit 2). Replay carries a verification-strategy mode selector, `--replay-mode {auto,stored,reconstruct}` (default `auto`: reconstruct when the recording carries a usable `reconstruction` section and the reader supports its embedded schema, else stored-frame verification; [file 13, §14.2.1]), and verification replay reports the closed outcome set of [file 13, §14.2.1] with exit code 0 for a verified outcome, 1 for a diverged, `diverged-stored`, or `reconstruction-unavailable` outcome, and 2 for usage/environment faults. Because reconstruction replay *executes* the embedded application document, it inherits the `run` trust pipeline of §8.4.3 for untrusted input: the embedded document starts at the `restricted` profile / inspect-only tooling stance, elevation to the document's declared profile requires an explicit, attributable `--trust` grant on the replay invocation, and the executable-artifact classification is displayed before execution exactly as for `run` (AVUI-CFG-026; ADR-0003). The recording storage format, metadata header, and replay mechanics are owned by [file 13]; this chapter owns only the CLI surface. Fourth, `doctor` is diagnostic only: it reports and suggests, and never repairs or rewrites anything (AVUI-CLI-011).

#### 8.6.2 The flag table

Flags are stable spellings shared across commands (AVUI-CLI-008) [retained item 124]. Table 8.11 fixes the set for 1.0; unknown flags are usage errors, and every flag has a documented interaction with the document's `settings` section (flags override settings; settings override defaults).

**Table 8.11 — CLI flag table**

| Flag | Arity | Effect | Applies to |
|---|---|---|---|
| `--set KEY=VALUE` | repeatable | Supply `${arg:}` interpolation values; dot-paths address document keys | run, validate, reload, inspect |
| `--theme NAME\|PATH` | single | Override the document's theme selection | run, record, theme preview |
| `--state PATH` | single | Override the primary snapshot file path ([file 13] defaults and derived backup/lock names) | run, record |
| `--no-persist` | boolean | Ignore and never write snapshot state | run, record |
| `--no-shell` | boolean | Hard-refuse `shell: true` sources at validation (AVUI-CFG-002) | run, validate, reload, inspect |
| `--plugin-path PATH` | repeatable | Directories searched for plugin references; never world-writable ([file 14]) | run, validate, inspect, doctor |
| `--log PATH`, `--log-level LEVEL` | single | Diagnostic log target and level `{debug,info,warning,error}` | all |
| `--fps N` | single | Override target frame rate within backend bounds | run, record |
| `--ascii` | boolean | Force ASCII glyphs and the 8-color tier | run, replay |
| `--colors {auto,truecolor,256,16,8,mono}` | single | Override the color-tier resolution of [file 04] | run, replay, theme preview |
| `--record PATH` / `--replay PATH` | single | Record the display-list stream / replay instead of live sources; the flag spelling and the positional `record`/`replay` commands of Table 8.10 are one contract and cannot be mixed in one invocation | run (record); replay |
| `--replay-mode {auto,stored,reconstruct}` | single | Verification-strategy selector for replay: `auto` (default; reconstruct when the recording carries a usable reconstruction section, else stored-frame), `stored` (always stored-frame), `reconstruct` (require reconstruction; an unsupported recording is a content failure, exit 1) ([file 13, §14.2.1]; ADR-0003) | replay |
| `--control ADDRESS` | single | Control endpoint (socket/address) of the running instance that receives a validated reload request; no ambient instance discovery exists | reload |
| `--allow-provider-restart` | boolean | Admit `provider-restart` deltas of the reload classification (default false; maps onto the `config.reload` request `allow` object; no flag admits `restart-required` deltas) | reload |
| `--allow-view-rebuild` | boolean | Admit `view-rebuild` deltas of the reload classification (default false; maps onto the `config.reload` request `allow` object) | reload |
| `--format {text,json}` | single | Select machine-readable output where required by Table 8.10 | validate, inspect, explain-layout, doctor, schema, record/replay metadata, version, config subcommands |
| `--profile NAME` | single | Request a profile different from the document's declaration (subject to §8.4.3 trust elevation) | run, validate |
| `--trust {inspect-only,restricted,trusted}` | single | Record an explicit trust grant per §8.4.3 | run, validate, replay |

Machine-readable output is mandatory where Table 8.10 marks it (AVUI-CLI-007): `--format json` must be available and stable for validation, inspection, layout explanation, doctor, schema, record metadata, and replay metadata, and its shape is versioned with the schema so automation can depend on it [RAT §9]. The `--no-shell` flag is the CLI enforcement point of the shell escape hatch: with it in force, a `shell: true` declaration is a validation error regardless of trust grants (AVUI-CLI-009; semantics owned by [file 06], AVUI-CFG-002) [DS:DATA-010].

#### 8.6.3 Declarative MCP/AHP enablement and the local control endpoint

MCP and AHP are optional adapters over the protocol-neutral control plane, and they are disabled by default [SRC-C N-46; D-27]. This chapter owns only the declarative *enablement keys* and their validation posture; every runtime semantic — transports, sessions, capability checks, consent routing, audit — is owned by [file 10] [RAT §8]. The declarative surface is the `control` section:

```yaml
control:
  endpoint:
    enabled: true                 # default false; local control endpoint (ADR-0002)
    # path: optional explicit path; default <app>.control.sock in the
    # instance's state directory, next to <app>.lock ([file 13, §14.1.2])
  mcp:
    enabled: true                 # default false
    transport: stdio              # stdio | streamable-http
    capabilities: [state.read, command.invoke]   # grant IDs of the file 10, Table 11.11 matrix
  ahp:
    enabled: false
    channels: [agent-session]
```

Validation treats the control plane as least-privilege authority (AVUI-CLI-013). An `enabled: true` block is a validation error in two cases: when the active profile declares no control plane — including `embedded-minimal` and `restricted` — and when the document's effective trust stance (§8.4.2) is inspect-only or restricted. The tooling non-execution posture is deliberately not a third case: `validate` and `inspect` never start a control-plane transport, but they validate an enable block on its merits against the document's selected profile and stance, so a document whose selected profile admits the control plane and whose stance is trusted — for example an agent-repl or trusted document declaring the block above — validates cleanly with nothing executing. Capability names in the block must resolve against the declared profile's capability matrix or validation fails; and any document content that is meaningful only to the control plane — for example control-plane-exposed selection sets or agent-targeted command declarations — is a validation error when no corresponding enable block is present. Enabling an adapter never grants ambient authority beyond the listed capabilities ([SRC-C N-62] cross-reference), and `avui inspect --format json` reports the parsed enablement blocks so reviewers can see exactly what a document asks for.

The `control.endpoint` enablement key follows the same posture, extended per ADR-0002. `control.endpoint.enabled` (default `false`; no scaffolding or preset turns it on) declares the instance's local control endpoint: a local Unix-domain socket (POSIX) or named pipe (Windows) created mode `0600` inside the `0700` state directory, served only when the document declares it, carrying the shared framed envelope of [file 03, Schema 4.1] with ordinary `avui.control/v1` envelopes ([file 10, §11.7.1]) — the same-user peer-credential verification and local-only posture of that endpoint are owned by [file 10, §11.7.1], and the `avui.instance/v1` state record that publishes its path is owned by [file 13, §14.1.2]. The key validates exactly like the MCP/AHP enablement blocks: a validation error under any profile that declares no control plane and under an inspect-only or restricted trust stance (AVUI-CLI-013).

#### 8.6.4 Optional scaffolding and schema-aware authoring

Two tooling capabilities are specified but explicitly `optional-capability`, not stable-1.0 CLI requirements [SRC-C N-43, N-44]. The scaffolding command `avui new app|widget|provider|theme` (AVUI-CLI-014) generates idiomatic skeletons — a declarative `avui.app/v1` document for `app`, and registered-type skeletons with config-schema stubs for `widget`, `provider`, and `theme`, in the C++ or Python idiom selected by `--lang`; generated output must validate cleanly against the published schema, so scaffolding doubles as a living example. Schema-aware authoring support (AVUI-CLI-015) comprises the published JSON Schema at a stable URI, editor completion and validation bindings, snippets, an example gallery, and migration codemods accompanying each schema revision; the artifacts are generated from the same shared model as the schema itself, which is what keeps completion lists, docs, and the validator in agreement.

#### 8.6.5 Worked example: one dashboard, two serializations

The following document declares a small two-provider dashboard — a clock label and a command-fed metrics table — under the `dashboard` profile. It is shown first in YAML and then in JSON; the two serializations are byte-different but model-identical, and `config normalize` reduces both to the same canonical model (AVUI-CFG-003, AVUI-CFG-029).

```yaml
# metrics.app.yaml — YAML 1.2 ergonomic authoring serialization
schema: avui.app/v1
application:
  name: Host Metrics
  id: com.example.host-metrics
  profile: dashboard
providers:
  clock: { type: timer, interval: 1.0, stale_after: 2.0 }   # scheduling fields per file 06, Table 7.9 (seconds)
  host-metrics:
    type: command                         # argv form; executable artifact (AVUI-CFG-001)
    argv: [/usr/bin/vmstat, "1"]
    interval: 2.0
    parser: { kind: jsonl }               # parser object form per file 06, Table 7.12
    stale_after: 5.0
models:
  metrics:
    type: table                           # model kinds per file 06, Table 7.18
    key: ts
    buffer: { capacity: 1000, eviction: drop-oldest }
bindings:
  - { id: clock_text, source: provider:clock, target: widget:clock-label.text }
  - { id: metrics_feed, source: provider:host-metrics, target: model:metrics.rows, merge: upsert, on_error: keep-last-good }
views:
  main:
    children:
      - { type: label, id: clock-label }
      - { type: table, id: metrics-table, model: model:metrics }
commands:
  sort-newest: { command: command:table.sort, args: { widget: metrics-table, key: ts, direction: descending }, agent: { exposure: safe } }   # registered framework command ID per file 04, §5.6
keymaps:
  - { key: "s", command: command:sort-newest }   # resolves to the document-declared command first (§8.2.2)
persistence:
  fields: [{ key: metrics-table.columns, type: column-widths, default: auto, sensitivity: public }]
```

```json
{
  "schema": "avui.app/v1",
  "application": {"name": "Host Metrics", "id": "com.example.host-metrics", "profile": "dashboard"},
  "providers": {
    "clock": {"type": "timer", "interval": 1.0, "stale_after": 2.0},
    "host-metrics": {"type": "command", "argv": ["/usr/bin/vmstat", "1"], "interval": 2.0, "parser": {"kind": "jsonl"}, "stale_after": 5.0}
  },
  "models": {"metrics": {"type": "table", "key": "ts", "buffer": {"capacity": 1000, "eviction": "drop-oldest"}}},
  "bindings": [
    {"id": "clock_text", "source": "provider:clock", "target": "widget:clock-label.text"},
    {"id": "metrics_feed", "source": "provider:host-metrics", "target": "model:metrics.rows", "merge": "upsert", "on_error": "keep-last-good"}
  ],
  "views": {
    "main": {"children": [
      {"type": "label", "id": "clock-label"},
      {"type": "table", "id": "metrics-table", "model": "model:metrics"}
    ]}
  },
  "commands": {"sort-newest": {"command": "command:table.sort", "args": {"widget": "metrics-table", "key": "ts", "direction": "descending"}, "agent": {"exposure": "safe"}}},
  "keymaps": [{"key": "s", "command": "command:sort-newest"}],
  "persistence": {"fields": [{"key": "metrics-table.columns", "type": "column-widths", "default": "auto", "sensitivity": "public"}]}
}
```

Loading either file through `avui validate` produces identical diagnostics (none, assuming `vmstat` is allowlisted under the active trust grant), identical executable-artifact classification from the `host-metrics` provider, and an identical normalized model; `avui explain-layout metrics.app.yaml --format json` and its JSON-file counterpart emit the same derivation tree, differing only in the source-line fields that name their respective files.

**Table 8.12 — Normative requirements: command-line interface**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CLI-001 | The CLI MUST expose the stable-1.0 command set of Table 8.10 (`run`, `validate`/`check`, `config normalize`, `config migrate`, `reload`, `inspect`, `explain-layout`, `doctor`, `record`, `replay`, `version`, `schema`); `theme preview` and `avui new` MAY be present as optional tooling. | Acceptance scenario run (CLI acceptance scenarios); Specification review | core-1.0 | retained item 123; [RAT §9] |
| AVUI-CLI-002 | Every CLI command that loads a configuration document MUST run the complete validation pipeline of §8.5.1 before acting; there MUST be no unvalidated execution path. | Acceptance scenario run (invalid document across commands); Specification review | core-1.0 | retained item 118; DS:CFG-050 |
| AVUI-CLI-003 | CLI exit codes MUST be: 0 success, 1 content failures (validation errors, rejected reloads), 2 usage/environment faults; the mapping MUST be documented and stable. | Acceptance scenario run (exit-code matrix) | core-1.0 | retained item 123 |
| AVUI-CLI-004 | `config normalize` MUST emit the canonical form of AVUI-CFG-029 to stdout or `--out`, MUST NOT modify its input, and MUST be composable as the pre/post stage of `config migrate`. | Unit or property test (CLI round-trip fixtures) | core-1.0 | retained item 119, 123 |
| AVUI-CLI-005 | `config migrate` MUST apply the versioned migrations of AVUI-CFG-012 to a requested target version, MUST write a new file rather than mutating its input, and MUST report the applied migration chain in the migration report. | Unit or property test (migration chain fixtures); Acceptance scenario run | core-1.0 | retained item 111, 123 |
| AVUI-CLI-006 | `reload` MUST address the target running instance only through an explicitly configured control endpoint (`--control ADDRESS` or the `endpoint.path` of the `avui.instance/v1` instance-state record per [file 13, §14.1.2]) with no ambient instance discovery, MUST signal that instance with the validated canonical document of AVUI-CFG-023 (the validated delta is computed and classified server-side by the instance and reported in the operation result), MUST exit 1 and leave the instance unmodified when the delta is rejected, and MUST report accepted and rejected changes separately. | Acceptance scenario run (reload accept/reject via CLI) | core-1.0 | [RAT §8]; retained item 123 |
| AVUI-CLI-007 | `--format json` MUST be available with stable, schema-versioned output shapes at minimum for validation, inspection, layout explanation, doctor, schema, record metadata, and replay metadata per [RAT §9]; Table 8.10 MAY mark additional commands as requiring it. | Acceptance scenario run (JSON shape fixtures); Schema validation test | core-1.0 | retained item 124; [RAT §9] |
| AVUI-CLI-008 | The flag set of Table 8.11 MUST be the stable 1.0 spelling; unknown flags MUST be usage errors; precedence MUST be flag over document `settings` over defaults. | Acceptance scenario run (precedence fixtures) | core-1.0 | retained item 124; DS:CFG-040 |
| AVUI-CLI-009 | With `--no-shell` in force, a `shell: true` declaration MUST be a validation error regardless of trust grants (enforcing AVUI-CFG-002 at the CLI boundary). | Acceptance scenario run (`--no-shell` hostile manifest) | core-1.0 | DS:DATA-010; [SRC-C C-12] |
| AVUI-CLI-010 | `record` MUST capture the display-list stream to the declared PATH and `replay` MUST reproduce recorded frames without live data sources, network, or the originating machine; the recording format, metadata header, and replay mechanics themselves are owned by [file 13], this row fixing only the CLI surface contract. | Headless golden display-list test (record/replay round trip) | core-1.0 | retained item 123; DS:CFG-040 |
| AVUI-CLI-011 | `doctor` MUST report terminal capabilities, backend availability, config/state path permissions, plugin-path hygiene, and secret-provider reachability, with suggested remediations, and MUST NOT modify any file or setting. | Acceptance scenario run (degraded-environment fixtures) | core-1.0 | retained item 123 |
| AVUI-CLI-012 | `version` MUST report tool, schema, profile-matrix, lint-catalog, and ABI versions; `schema` MUST emit the generated JSON Schema, the profile capability matrix, or the lint catalog exactly as published, selected by `--kind`. | Acceptance scenario run (output fixtures); Schema validation test | core-1.0 | retained item 123; [SRC-C N-26] |
| AVUI-CLI-013 | Control-plane enablement MUST be declarative, disabled by default, and least-privilege: an `enabled: true` block MUST be a validation error under any profile that declares no control plane (including `embedded-minimal` and `restricted`) and under an inspect-only or restricted document trust stance; the non-executing tooling posture of `validate`/`inspect` MUST NOT by itself reject an enable block that the selected profile and stance permit; listed capabilities MUST resolve against the active profile's capability matrix; control-plane-only content without a corresponding enable block MUST be a validation error. | Schema validation test (enablement corpus); Acceptance scenario run (undeclared control-plane use) | optional-capability | [SRC-C N-46, N-62; D-27]; [RAT §8] |
| AVUI-CLI-014 | `avui new app\|widget\|provider\|theme`, when present, MUST generate skeletons in the selected C++/Python/declarative idiom that validate cleanly against the published schema. | Acceptance scenario run (generate-then-validate) | optional-capability | [SRC-C N-43] |
| AVUI-CLI-015 | Schema-aware authoring support, when present, MUST publish the generated JSON Schema at a stable URI and MUST generate editor completion, snippets, the example gallery, and migration codemods from the same shared model as the validator. | Delivery-pipeline inspection; Acceptance scenario run (codemod fixtures) | optional-capability | [SRC-C N-44] |

### 8.7 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 8 per outline §8 and ratifications: data-model-first schema with `avui.app/v1` skeleton (Schema 8.1) and loader parity; top-level sections table (Table 8.2); namespaced references, stable type names, no serialized callables; versioning/migration/deprecation/unknown-key/`x-` extension policy; includes with cycle detection, provenance, bounded expansion, network off by default; typed interpolation with `${secret:}` references and redaction; config packages with lockfile; hot reload limited to themes plus explicit validated `reload`; named profile table (Table 8.6) and profile capability matrix (Schema 8.2); trust stances and restricted/inspect-only default posture; ten-stage validation pipeline (Table 8.8), canonical normalization, `explain-layout`, lint catalog (Schema 8.3); CLI command table (Table 8.10) and flag table (Table 8.11) with mandatory `--format json`; declarative MCP/AHP enablement keys; optional scaffolding and schema-aware authoring; dual-serialization worked example (§8.6.5). | AVUI-CFG-003…032, AVUI-CLI-001…015 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: aligned the declarative spelling with [file 06] — provider kinds of Table 7.7 (`timer`, `command`, `command-stream`, …; `http`/`stream-socket` only where enabled), scheduling fields in seconds (`interval`, `stale_after`; no `*_ms` aliases), parser object form `{kind: …}`, model `buffer: {capacity, eviction}`, binding fields per Schema 7.2 (`id`, `merge`, `on_error`, …), named `views` mapping, and `settings.target_fps` ([file 04]); Schema 8.1 and the §8.6.5 YAML/JSON examples now share [file 06]'s field model; added `${cfg:}` to the closed interpolation grammar with DAG/cycle rejection (Table 8.4, AVUI-CFG-019); reordered the validation pipeline to includes → interpolation → structural/schema → semantic/security/post-build (Table 8.8, AVUI-CFG-027) with interpolation acknowledged as a designed extension of the legacy pipeline; separated the tooling non-execution posture from the document trust stance so `validate` accepts control-plane enablement under admitting profiles/stances while executing nothing (§8.4.2, §8.6.3, AVUI-CFG-025, AVUI-CLI-013); denied `shell: true` by default in `dashboard` and fixed provider-kind spelling (`command`, `command-stream`; Table 8.6, Schema 8.2); defined the `command:` reference resolution order (document declarations, then registered framework/application command IDs); made `avui reload` address instances only through an explicitly configured control endpoint (`--control`, new Table 8.11 row); unified the record/replay positional and flag spellings into one contract with mechanics delegated to [file 13]; removed the unspecified "signed package allowance"; enumerated the 1.0 custom tag set as exactly `!append`; marked `application.version` optional; worked-example command now references the registered `table.sort` command ID; provenance columns cleaned of non-provenance tokens; verification-method capitalization normalized to the [file 00] registry. | AVUI-CFG-009, 019, 024, 025, 027, AVUI-CLI-006, 007, 010, 013 | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (1 row: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-CFG-010 | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass (editorial, file 16 review finding): the §8.6.3 enablement example now lists capability grants that exist in the owning grant matrix of [file 10, Table 11.11] — `state.read` and `command.invoke` replace the unregistered `widgets.read` and `commands.invoke-approved` — preserving the example's least-privilege read-plus-approved-invoke intent and matching the hybrid worked example of [file 16, §17.3.1]. No requirement row changed; AVUI-CLI-013 already requires listed capabilities to resolve against the profile's capability matrix. | AVUI-CLI-013 (example content only; row unchanged) | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-08-31 | Implementation reconciliation clarified the existing Schema 8.1 persistence-key spelling as `<stable-id>.<field-key>`, with longest planned stable-ID prefix resolution so identifiers containing dots remain unambiguous. Snapshot storage remains the resolved stable ID plus object-local key, as already required by AVUI-SER-003; no requirement row changed. | AVUI-CFG-032 (prose context only; row unchanged) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation made the dashboard worked example satisfy the already-owned timer freshness contract by declaring `stale_after`. The generated control schema now spells the protocol-specific MCP transport values (`stdio`, `streamable-http`, `websocket`) and AHP transport/channel values (`ipc`, `message-port`, `websocket`; bounded unique `channels`) already published by files 07 and 10. No requirement row changed. | AVUI-CFG-006, AVUI-CLI-013 (example/schema realization only; rows unchanged) | implementation reconciliation / pending review |
| 1.0.0-draft.0 | 2026-09-01 | Implementation reconciliation added the concrete `settings.agent_model` spelling to Schema 8.1 and the generated schema: a required resolved provider reference plus an optional bounded non-secret parameter-default map, as owned by file 09 Table 10.10. No requirement changed. | AVUI-CFG-004, AVUI-AGT-018…020 (schema realization only) | implementation reconciliation / pending review |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
