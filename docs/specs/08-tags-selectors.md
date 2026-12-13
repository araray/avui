## 9. Tags, Selectors, and Group Operations

**Document control:** version `1.0.0-draft.1`; status: draft; master file `08-tags-selectors.md` of the 17-file Markdown master set; depends on files 02 (identity, tag semantics, state dimensions, `avui://` grammar), 04 (style-selector and event-pattern surfaces), and 05 (widget targets, registered type names); feeds files 07 (declarative selector strings), 09 (agent operations), 10 (selection sets in the control plane), 13 (tag-scoped telemetry emission, inspector plumbing), 14 (threat model), and 15 (migration acceptance).

- **Last change:** 2026-08-25 — review revision pass 1 (see §9.7).
- **Change summary:** specified the tag model with normalization, reserved namespaces, provenance, and derived tags; owned the concrete tag query grammar with precedence, complexity bounds, compilation, deterministic ordering, and diagnostics; owned the shared bounded predicate core and combined selector syntax unifying the event, style, and query surfaces; specified the incrementally maintained live tag index with query-plan diagnostics; specified the selection-set schema (Schema 9.1); specified the group operation matrix with validation and precondition columns and the `*@prod,!deprecated` worked example; specified the legacy tag-operation mapping and tag-scoped telemetry semantics; revision pass 1 rebuilt the query grammar as declared ABNF with whitespace rules, compact type selectors, the explicit `type:<name>` form, deterministic atom disambiguation, and query normalization; corrected worked-example arithmetic, legacy aliases, verification-method phrases, cross-references, Schema 9.1 provenance vocabulary, index-structure ownership, and document control.
- **Affected canonical requirement IDs:** AVUI-TAG-003…026.
- **Reviewer / approver:** drafting stage + independent reviewer (revision pass 1) / pending Stage 4 integration review per [file 00, §1.3.2].

This chapter elevates tags from a convenience to a first-class algebra [SRC-C C-10, D-13]: a queryable, indexed, operable naming layer over the widget tree. File 02 owns tag identity semantics — IDs unique, tags non-unique, paths structural (retained item 125), deterministic document-order query results (AVUI-DOM-008), the reserved `user.*` foundation (AVUI-TAG-001), and provenance recording (AVUI-TAG-002). File 04 owns the style-selector surface ([file 04, §5.5.1]) and the event-pattern surface ([file 04, §5.6.9]). File 05 owns the widget contract those surfaces match against. This chapter owns everything shared: the tag string model, the concrete tag query grammar, the bounded predicate core every surface compiles to [RAT §5], the live tag index, selection sets as addressable control objects, and the group operations API. Requirement tables use the five-field row format of [file 00, §1.1.4]; this chapter continues the `AVUI-TAG-*` sequence after AVUI-TAG-001…002, which are owned by [file 02].

### 9.1 Tag Model

#### 9.1.1 Tag strings, normalization, namespaces, provenance, and derived tags

A tag is a namespaced string label attached to any number of widgets — for example `prod`, `agent:planner`, or `os:linux` [SRC-C N-20]. Tags are the primary mechanism by which applications find, filter, style, route events to, and operate on groups of widgets without holding object references; this was the one unambiguously successful idea in the legacy tag mechanism and is retained deliberately [SRC-A §5.1, §39.2]. The lexical grammar is closed (AVUI-TAG-003):

```text
tag       = segment [ ":" segment ]      ; at most one namespace separator
segment   = 1*32(tag-char)
tag-char  = ALPHA / DIGIT / "-" / "_" / "."
```

Normalization applies before any storage, comparison, or matching: surrounding whitespace is trimmed, the text is transformed to Unicode NFC, and ASCII uppercase is folded to lowercase; the normalized form must match the grammar above and is the only form ever compared (AVUI-TAG-003). Length is bounded in exactly one place: the normalized form is at most 64 characters total. The grammar's 32-character segment bound alone would admit 65 characters for a namespaced tag, so the 64-character total is the operative bound and a two-segment tag is limited to 63 characters of segment content. Matching is therefore exact and case-sensitive over the normalized form; `Agent:Planner` and `agent:planner` denote the same tag. A tag with no `:` is a bare tag; the segment before `:` is the namespace, and the segment after it is the name. Prefix queries such as `agent:*` range over one namespace (§9.2.1).

Namespaces divide assignment authority. Table 9.1 enumerates the reserved namespaces; all other namespaces are open to applications, themes, and plugins [SRC-C N-20].

**Table 9.1 — Reserved tag namespaces**

| Namespace | Assigning authority | Rule |
|---|---|---|
| `user` | Applications only | Reserved per AVUI-TAG-001: the framework never assigns, emits, styles, or matches framework-internal tags beneath it, so user taxonomies are forward-compatible [DS:EVT-002]. |
| `sys` | The framework runtime only | Carries framework-assigned runtime tags (for example lifecycle markers published by the runtime). Assignment from configuration, application code, themes, or plugins is a validation error. |
| `avui` | The specification only | Reserved for future standardized tags defined by this document set; currently empty. Assignment by any other authority is a validation error. |

Every (widget, tag) assignment carries provenance — one of `config`, `code`, `theme`, or `plugin` — recording which authority attached the tag, per AVUI-TAG-002 [SRC-C N-20]. Provenance is metadata, not a tag; it is queryable through the `from(...)` predicate of §9.2.1, which is what allows styling, group operations, and audit views to filter by origin (for example, all plugin-attached tags). Where several authorities attach the same tag to one widget, each assignment is recorded; removal by one authority removes only its own assignment, and the tag persists while any assignment remains.

Tags are static by default: they change only through explicit assignment. As an optional capability, a widget type or application may register **derived tags** computed by a named derivation from declared property dependencies — for example, a derivation that attaches `stale-data` while a bound provider is stale (AVUI-TAG-006) [SRC-C N-20]. Derived tags are read-only: direct assignment to a derived tag name is a validation error, and they are recomputed only when a declared dependency invalidates, so index maintenance (§9.3) stays incremental. Their provenance is the authority that registered the derivation.

**Table 9.2 — Normative requirements: tag model**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-003 | Tags MUST be namespaced strings conforming to the lexical grammar of §9.1.1; normalization (trim, Unicode NFC, ASCII lowercase folding) MUST be applied before storage, comparison, or matching; normalized forms exceeding the 64-character total bound or violating the grammar MUST be rejected with a diagnostic naming the offending value and its source location. | Unit or property test (normalization corpus); Schema validation test (configuration validation) | core-1.0 | [SRC-C N-20, C-10] |
| AVUI-TAG-004 | The reserved namespaces MUST be exactly those of Table 9.1: `user` per AVUI-TAG-001, `sys` framework-assigned only, and `avui` specification-reserved; assignment beneath `sys` or `avui` by configuration, code, theme, or plugin MUST be a validation error. | Unit or property test; Schema validation test (configuration validation); Specification review (namespace lint) | core-1.0 | [SRC-C N-20]; DS:EVT-002 |
| AVUI-TAG-005 | Provenance MUST be recorded per (widget, tag) assignment from the set {config, code, theme, plugin}; removal by one authority MUST NOT remove another authority's assignment of the same tag; provenance MUST be queryable through the `from(...)` predicate of §9.2.1. | Unit or property test (multi-authority assignment/removal; predicate truth tables) | staged-1.0 | [SRC-C N-20, C-10]; AVUI-TAG-002 refinement |
| AVUI-TAG-006 | Derived tags MAY be supported; where supported, they MUST be computed by a registered named derivation over declared property dependencies, MUST be read-only (direct assignment is a validation error), and MUST be recomputed only when a declared dependency invalidates. | Unit or property test (derivation recompute accounting); Specification review (capability-profile declaration check) | optional-capability | [SRC-C N-20] |

### 9.2 Tag Query Language

#### 9.2.1 Grammar productions

The tag query language is a bounded boolean algebra over per-widget predicates [SRC-C N-21]. It inherits the legacy channel-selector operators — `,` for AND, `|` for OR, `!` for NOT [SRC-B §7.2] — and adds grouping parentheses and typed atoms. The grammar is declared in ABNF (RFC 5234) with two stated deviations: quoted literals are matched case-sensitively, and case-normative positions use explicit code-point ranges. All nonterminals are defined here or in §9.1.1:

```text
query           = or-expr
or-expr         = and-expr *( s "|" s and-expr )       ; OR
and-expr        = unary *( s "," s unary )             ; AND
unary           = "!" s unary / primary                ; NOT, right-recursive
primary         = "(" s query s ")" / atom
atom            = id-pred / state-pred / any-type / from-pred
                / explicit-type / compact-type / prefix / tag-atom
id-pred         = "#" ident                            ; exact widget ID, e.g. #refresh
state-pred      = ":" pseudo-state                     ; e.g. :disabled
any-type        = "*"                                  ; matches every widget
from-pred       = "from(" s authority s ")"
authority       = "config" / "code" / "theme" / "plugin"
explicit-type   = "type:" type-name                    ; unambiguous type matching
compact-type    = type-name *( "." tag-ref / ":" pseudo-state )
                                                     ; e.g. Table.metrics, Button:disabled
type-name       = ALPHA-UPPER *( ALPHA / DIGIT / "-" ) ; uppercase-leading registered type name
prefix          = segment ":" "*"                      ; namespace prefix, e.g. agent:*
tag-atom        = segment [ ":" segment ]              ; the tag production of §9.1.1
tag-ref         = 1*32( tag-char-no-dot )              ; compact-suffix tag: one dot-free segment
segment         = 1*32( tag-char )                     ; as §9.1.1
tag-char        = ALPHA / DIGIT / "-" / "_" / "."      ; as §9.1.1
tag-char-no-dot = ALPHA / DIGIT / "-" / "_"
pseudo-state    = ident                                ; closed set of [file 04, §5.5.1]
ident           = 1*( ALPHA / DIGIT / "-" / "_" )
s               = *( SP / HTAB )                       ; insignificant whitespace
ALPHA-UPPER     = %x41-5A                              ; A-Z
```

Atom classification is deterministic and is decided from the first character of the atom, before any case folding: `#` begins an ID predicate, `:` a state predicate, a lone `*` is the any-type atom, `from(` the provenance predicate, and `type:` followed by an uppercase-leading name the explicit type predicate. Any other atom whose first character is an uppercase ASCII letter is a compact type selector. Because tags normalize to ASCII lowercase (§9.1.1), no normalized tag ever begins with an uppercase letter, so a compact type selector can never collide with a tag atom. Every remaining atom is a tag atom, or a prefix atom when it ends in `:*` (the longest-match case: `agent:*` is one prefix atom, not a tag atom with a literal `*`, which the tag grammar of §9.1.1 forbids). An uppercase-leading atom whose name is not a registered widget type produces the reserved/unknown-type diagnostic of AVUI-TAG-010; it is never silently reinterpreted as a tag predicate. A tag carrying a `.` cannot appear as a compact suffix (`tag-ref` excludes `.`); authors write such tags as bare tag atoms in an explicit AND composition. The `type` selector namespace is not a reserved tag namespace (Table 9.1): `type:` followed by an all-lowercase name parses as an ordinary namespaced tag, because only the uppercase-leading form is unmatchable as a normalized tag.

A compact type selector with suffixes is surface sugar for AND composition over the shared predicate core: `Table.metrics` denotes exactly `Table,metrics` — type `Table` AND tag `metrics` — and `Button:disabled` denotes type `Button` AND pseudo-state `disabled`. The explicit form `type:<name>` is available wherever an author wants type matching spelled unambiguously, including inside negation and grouping where a compact form would read poorly.

**Query normalization.** Tag normalization (§9.1.1) is not sufficient by itself: a query string is normalized as a whole before compilation, and the normalized form is the only form compiled, stored (for example in Schema 9.1 `query` fields), and compared. Normalization comprises: (1) surrounding whitespace is trimmed and interior CR/LF is rejected, so a query is a single line; (2) the text is transformed to Unicode NFC, matching the tag rule of §9.1.1; (3) insignificant whitespace `s` may surround the operators `,`, `|`, `!`, parentheses, and the `from(...)` arguments, but never appears inside an atom, so `prod , !deprecated` and `prod,!deprecated` denote the same query; (4) tag atoms and compact tag suffixes are folded to ASCII lowercase per §9.1.1, while type-name operands match the registered type names of [file 05] ASCII case-insensitively and are stored in the registered spelling when the type is known; (5) compact forms desugar into the predicate AST as specified above, so the AST of `Table.metrics` is identical to the AST of `Table,metrics`. Two selector texts that normalize to the same AST compile to the same matcher. The complexity bounds of §9.2.2 are measured against the normalized text.

**Table 9.3 — Tag query grammar productions**

| Production | Surface form | Matching semantics | Example |
|---|---|---|---|
| Exact tag | `prod` | Widget carries the normalized tag `prod`. | `prod` |
| Namespace prefix | `agent:*` | Widget carries any tag in namespace `agent`. | `agent:*` |
| AND | `a,b` | Both operands match; left-to-right, any arity. | `prod,os:linux` |
| OR | `a\|b` | At least one operand matches; any arity. | `dash\|alerts` |
| NOT | `!a` | Operand does not match; binds tightest. | `!deprecated` |
| Grouping | `(a\|b),c` | Parentheses override precedence. | `(prod\|staging),!deprecated` |
| Type predicate | `Table`, `type:Table`, `*` | Widget's registered stable type name per [file 05] equals the operand (ASCII case-insensitive); `*` matches every widget. The bare form is the compact type selector and requires an uppercase-leading name; `type:<name>` is the explicit form. | `Table` |
| Compact type composition | `Table.metrics`, `Button:disabled` | Surface sugar for the AND of a type predicate with tag and/or pseudo-state suffixes; desugars under query normalization (§9.2.1). | `Table.metrics` |
| ID predicate | `#refresh` | Widget ID equals the operand; matches at most one widget per AVUI-DOM-006. | `#refresh` |
| State predicate | `:disabled` | The pseudo-state projection of the widget's state dimensions holds; the pseudo-state set is defined by [file 04, §5.5.1] and adds no state storage (AVUI-STA-001). | `Button:disabled` |
| Provenance predicate | `from(plugin)` | At least one matching-tag assignment on the widget carries the named provenance. | `metrics,from(plugin)` |

Operator precedence is fixed: `!` binds tightest, then `,` (AND), then `|` (OR); parentheses are the only override (AVUI-TAG-007). This keeps the legacy reading of `*@prod,!deprecated` — `prod` AND NOT `deprecated` — valid without parentheses [SRC-B §7.2]. Type and ID atoms compose with tag atoms through the same operators, and compact composition is sugar over that algebra, so `Table.metrics` (type `Table` AND tag `metrics`), `Button:disabled` (type `Button` AND pseudo-state `disabled`), and `#refresh` are ordinary queries, not special forms [SRC-C retained item 129].

#### 9.2.2 Compilation, complexity bounds, ordering, and diagnostics

A query string is compiled once into an immutable matcher and reused; recompilation occurs only when the query text changes (AVUI-TAG-009) [DS:EVT-010]. Compilation validates against the bounded-complexity envelope (AVUI-TAG-008): source text at most 512 characters, at most 64 atoms, at most 16 OR alternatives at any single level, and parenthesis depth at most 8. Exceeding any bound is a compile error with a source location, never silent truncation — the same bounded-everything principle applied to selectors [DS:SEC-009; SRC-A §29.6]. The bounds exist because selector text is untrusted-adjacent input in declarative files and control-plane requests; they make worst-case compile and match cost constant relative to the tree.

Evaluation semantics are pure functions of (compiled matcher, index generation): results are widget IDs in deterministic document order — the preorder traversal of the mounted tree with overlay subtrees ordered by the overlay stack — per AVUI-DOM-008, so identical trees and identical queries always produce identical result sequences [SRC-C retained item 126]. Golden tests, record/replay, group operations, and the control plane all rely on this repeatability.

Diagnostics are part of the language contract (AVUI-TAG-010). Parse errors carry the selector text, character position, and a correction hint. Compile-time reserved-selector diagnostics cover: unknown pseudo-state names (an error — the pseudo-state set is closed), unknown widget type names in configuration-time selectors (a lint warning, because plugins may register the type later; the compiled matcher simply matches nothing until then), and provenance authorities outside the closed set of §9.1.1 (an error). The unknown-type diagnostic applies to every type-atom form — an uppercase-leading compact type selector or a `type:<name>` form that names an unregistered type is diagnosed as an unknown type and is never silently reinterpreted as a tag predicate, which is the normative resolution of the tag-vs-type atom ambiguity of §9.2.1. A query that is provably empty at compile time — for example `!*` or an ID predicate inside a negated group that also requires the same ID — should produce a lint warning, since it almost always indicates an authoring error.

#### 9.2.3 The shared bounded predicate core and combined selector syntax

Styling, event routing, tag queries, inspector filters, and testing all match widgets; the ratified architecture gives them one engine rather than five [RAT §5]. The shared **bounded predicate core** is the atom set of Table 9.3 — tag, prefix, type, ID, state, and provenance predicates — plus the combinators NOT/AND/OR/grouping with the precedence of §9.2.1, the complexity bounds of §9.2.2, and the document-order guarantee of AVUI-DOM-008 (AVUI-TAG-011). Every surface compiles to this core: surface grammars may differ in delimiters, but predicate semantics, precedence, bounds, and ordering are identical across surfaces. File 04's style selectors are a restricted surface over this core (AVUI-STY-002): `.metrics` is the style-surface spelling of the tag predicate on `metrics`, and `Dialog Button` adds the style-only descendant combinator, which tests ancestry and is not part of the tag query language. File 04's event patterns are a second restricted surface matching event names rather than widgets [file 04, §5.6.9].

The **combined selector syntax** unifies the two for channel subscriptions and cross-cutting operations (AVUI-TAG-012) [SRC-C retained item 73; SRC-B §7.2]:

```text
combined = event-pattern [ "@" query ]         ; "@" separates the event part from the widget part
```

The `event-pattern` nonterminal is imported, not redefined: [file 04, §5.6.9] owns the event-pattern surface (dotted names from the event taxonomy of [file 04, Table 5.9], the wildcard `*`, and trailing-glob forms such as `table.*`). This chapter owns only the composition — the `query` nonterminal is the tag query grammar of §9.2.1 — plus the shared predicate core both surfaces compile to [RAT §5]. The `@` separator is unambiguous because neither event patterns nor the §9.2.1 grammar admit `@`, so the first `@` splits a combined selector.

A combined selector selects (event, widget) pairs: the event pattern filters the event, the tag query filters the originating widget. Where a combined selector is used in a widget-targeting surface — a query, a selection set, a group operation — the event-pattern component must be `*` or absent; any other event pattern is a diagnostic error, because event patterns cannot narrow widget membership (AVUI-TAG-012). Table 9.4 fixes the inventory examples [SRC-C retained item 129].

**Table 9.4 — Combined selector and query examples**

| Selector | Surface | Meaning |
|---|---|---|
| `table.row.activated@hosts` | Channel subscription | Row-activation events originating from widgets tagged `hosts` [SRC-B §7.2]. |
| `Table.metrics` | Style/query | Widgets of type `Table` carrying tag `metrics`. |
| `#refresh` | Query | The single widget with ID `refresh`. |
| `Button:disabled` | Style/query | Widgets of type `Button` whose enablement dimension is `DISABLED`. |
| `*@prod,!deprecated` | Combined/query | Any event from — or, in widget-targeting use, any widget carrying — tag `prod` and not tag `deprecated`. |

**Table 9.5 — Normative requirements: tag query language and predicate core**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-007 | Implementations MUST implement the grammar of §9.2.1 exactly, including its whitespace and atom-disambiguation rules, with precedence `!` > `,` (AND) > `\|` (OR) and parentheses as the only override; parse errors MUST produce diagnostics carrying the selector text, character position, and a correction hint. | Unit or property test (selector truth tables, shared across surfaces; error positions) | core-1.0 | [SRC-C N-21]; DS:EVT-010 |
| AVUI-TAG-008 | Query compilation MUST enforce the complexity envelope of §9.2.2 (≤512 characters of normalized text, ≤64 atoms, ≤16 OR alternatives per level, depth ≤8); exceeding any bound MUST be a compile error with source location and MUST NOT be silently truncated. | Soak, fuzz, or failure-injection run (adversarial selector corpus); Unit or property test | core-1.0 | [SRC-C N-21]; DS:SEC-009 analogue; [SRC-A §29.6] |
| AVUI-TAG-009 | A query string MUST be normalized per §9.2.1, compiled once into an immutable matcher, and reused; evaluation MUST be a pure function of the matcher and the index generation, and results MUST be returned in deterministic document order per AVUI-DOM-008. | Unit or property test (repeatability, golden ordering); Headless golden display-list test | core-1.0 | [SRC-C N-21]; DS:EVT-010; retained item 126 |
| AVUI-TAG-010 | Reserved-selector diagnostics MUST distinguish: unknown pseudo-state names (error), unknown type names in configuration-time selectors (lint warning), and invalid provenance authorities (error); an uppercase-leading compact type selector or `type:<name>` form MUST be treated as a type atom, MUST produce the unknown-type diagnostic when unregistered, and MUST NOT be silently reinterpreted as a tag predicate; provably empty queries SHOULD produce a lint warning. | Unit or property test (diagnostic catalog); Specification review (configuration lint) | staged-1.0 | [SRC-C N-21, N-29] |
| AVUI-TAG-011 | Styling, event routing, tag queries, inspector filtering, and testing MUST compile to the single bounded predicate core of §9.2.3; surface grammars MAY differ in delimiters but MUST share predicate semantics, operator precedence, complexity bounds, and deterministic ordering. | Specification review; Conformance parity suite (selector truth tables shared across surfaces) | core-1.0 | [RAT §5]; retained items 73, 127 |
| AVUI-TAG-012 | The combined selector syntax `event-pattern @ tag-query` MUST be supported for channel subscriptions, with the event-pattern grammar imported from [file 04, §5.6.9]; in widget-targeting surfaces the event-pattern component MUST be `*` or absent, and any other event pattern MUST be a diagnostic error. | Unit or property test (surface rejection corpus) | core-1.0 | retained item 73; DS:EVT-010 |

### 9.3 Live Tag Index

#### 9.3.1 Incremental maintenance, invalidation, and query plans

Answering tag queries by scanning the widget tree would make every group operation, style resolution, and channel dispatch linear in tree size; the legacy `get_win_by_tag` linear scan is the inherited behavior being replaced [SRC-A §5.1]. The Application therefore maintains a **live tag index** alongside the ID index of [file 02, §3.3.1], updated incrementally rather than rebuilt (AVUI-TAG-013) [SRC-C N-22]. Its structures are: an exact-tag map from normalized tag to the ordered set of widget IDs carrying it; a namespace map from namespace to its member tags, which makes prefix queries such as `agent:*` index-driven rather than scanning; a per-widget list of its tags with provenance; and a monotonically increasing index generation counter. The index deliberately does not duplicate the structures that serve type and ID atoms: ID predicates are answered by the Application ID index of [file 02, §3.3.1], and type predicates by a per-registered-type membership set maintained from mount/unmount notifications under the registered-type rules of [file 05] (AVUI-WID-002); the query planner consumes both as indexable terms without this chapter re-specifying them. Ordering inside each indexed set is document order, so queries emit ranked results without a final sort.

Invalidation is transactional with the tree mutation that causes it (AVUI-TAG-013): mount, unmount, explicit tag assignment or removal, and derived-tag recomputation (§9.1.1) update the index within the same runtime-queue transaction that applies the tree or tag change, and bump the generation once. Because structural mutation is forbidden between the layout and commit phases of a frame per [file 04, §5.2.1] (AVUI-REN-009), a query evaluated at any observation point sees a consistent generation; stale membership — a result containing an unmounted widget or missing a newly tagged one — is never observable. Compiled matchers (§9.2.2) are generation-independent; evaluation binds a matcher to the current generation.

Query execution is costed by a query plan (AVUI-TAG-014). The compiler classifies each atom as **indexable** (exact tag, prefix, ID, type) or **filter-only** (state, provenance, negated terms). The planner selects as driving term the indexable AND-member with the smallest known candidate count — exact-tag counts are maintained by the index, so this choice is free — evaluates residuals per candidate, and emits survivors in document order. Worst-case cost is proportional to the driving term's candidate count plus result size, not to tree size; exact-tag and ID lookup are expected O(1), and prefix lookup is proportional to the namespace's membership. A query with no indexable positive term (for example `!deprecated` alone) falls back to a documented tree scan, which the plan diagnostic names explicitly so authors can add a driving term.

Query-plan diagnostics are first-class devtools output (AVUI-TAG-015) [SRC-C N-22]: for each compiled query the inspector and `inspect --format json` surface the driving term, per-term candidate counts, residual filters, the generation evaluated, and whether a tree-scan fallback occurred. This makes "why is this subscription slow" answerable from data rather than guesswork, and feeds the telemetry aggregation of §9.6.3.

**Table 9.6 — Normative requirements: live tag index**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-013 | The Application MUST maintain the tag index incrementally: mount, unmount, tag assignment/removal, and derived-tag recomputation MUST update the index within the same runtime-queue transaction as the causing mutation, and a query MUST never observe stale membership relative to its evaluation point. | Unit or property test (mutation/query interleavings; index vs. tree-scan equivalence) | core-1.0 | [SRC-C N-22] |
| AVUI-TAG-014 | Query cost MUST be bounded by the driving term's candidate count plus result size; exact-tag and ID lookup MUST be expected O(1); prefix lookup MUST be served from the namespace index; a query with no indexable positive term MAY fall back to a tree scan, which MUST be reported in the plan diagnostic. | Performance gate (microbenchmark against the reference environment of [file 15]); Unit or property test (plan selection) | staged-1.0 | [SRC-C N-22]; D01:PERF-010 analogue |
| AVUI-TAG-015 | Query-plan diagnostics — driving term, candidate counts, residual filters, index generation, and fallback flag — MUST be exposed to devtools and to `inspect --format json`. | Unit or property test (headless inspection); Acceptance scenario run (CLI `inspect --format json`) | staged-1.0 | [SRC-C N-22, N-41] |

### 9.4 Selection Sets

#### 9.4.1 Named live and frozen sets as addressable control objects

A query produces an ephemeral result list; a **selection set** gives that result a name, an address, and an operational lifetime [SRC-C N-23]. Selection sets exist so that the same membership can be inspected, styled, operated on by group operations (§9.5), exposed through the control plane of [file 10], and filtered in the inspector of [file 13] without re-deriving it at each consumer. Two modes exist. A **live** set stores its query and re-resolves membership against the current index generation on access, so it tracks the tree as tags and widgets change. A **frozen** set records membership at capture time as stable widget IDs and never changes, making it the correct basis for auditable batch operations and for control-plane references that must denote the same members across a multi-step workflow.

Selection sets are addressable control objects per [file 02, §3.5]: `avui://app/{app}/selection/{set}` (AVUI-TAG-016). Names are unique per Application; creating a duplicate name is an error naming both claimants, mirroring the ID rule of AVUI-DOM-006. Frozen-set members that have since unmounted are **dangling**: group operations skip them, and the set reports them in its `dangling` count rather than failing. Live sets carry a revision counter bumped whenever re-resolution changes membership, which lets watchers and telemetry subscriptions avoid redundant work.

Devtools can show, for each member, **why it matched** (AVUI-TAG-018) [SRC-C N-23]: the normalized atom or atoms whose truth established membership — for example `tag:prod` — recorded at resolution time. Membership reasons make selection debuggable in complex agent harnesses where overlapping tags are the norm. Schema 9.1 defines the serialized form.

**Schema 9.1 — Selection set (`avui.selection/v1`, normative)**

```json
SelectionSet := {
  $schema    : "avui.selection/v1",
  id         : string,              // stable set ID, unique per Application
  name       : string,              // author-assigned name, unique per Application
  address    : string,              // avui://app/{app}/selection/{set}
  mode       : "live" | "frozen",
  query      : string,              // normalized selector text (widget-targeting surface)
  provenance : "config" | "code" | "theme" | "plugin",
                                    // authority that created the set; the closed set of §9.1.1.
                                    // Programmatic creation, including control-plane-originated
                                    // operations, records "code"; external-agent origin metadata
                                    // is carried by the control-plane audit records of [file 10],
                                    // not by this field.
  created    : { seq: uint64, ts_ms: int64 },   // runtime sequence + monotonic clock
  revision   : uint64,              // live: bumped on membership change; frozen: 0
  generation : uint64,              // index generation at last resolution
  members    : [Member],            // frozen: captured; live: last resolution
  stats      : { matched: uint32, dangling: uint32 }
}
Member := {
  widget  : string,                 // stable widget ID (never a structural path)
  address : string,                 // avui:// widget address at resolution
  reasons : [string],               // atoms that established membership, e.g. "tag:prod"
  rank    : uint32                  // document-order rank at resolution; output order
}
```

**Table 9.7 — Normative requirements: selection sets**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-016 | A query MUST be able to produce a named selection set in live or frozen mode conforming to Schema 9.1; selection sets MUST be addressable as `avui://app/{app}/selection/{set}`, and names MUST be unique per Application with duplicate creation rejected and both claimants named. | Schema validation test; Unit or property test (addressing round trip) | staged-1.0 | [SRC-C N-23, N-48] |
| AVUI-TAG-017 | Frozen sets MUST record membership as stable widget IDs and MUST NOT change after capture; members that later unmount MUST be reported as dangling and skipped by operations rather than causing failure; live sets MUST re-resolve against the current index generation on access and MUST bump `revision` exactly when membership changes. | Unit or property test (unmount after capture; revision accounting) | staged-1.0 | [SRC-C N-23]; AVUI-DOM-007 |
| AVUI-TAG-018 | Each member MUST carry the membership reason(s) establishing its match, and member output MUST be ordered by document-order rank per AVUI-DOM-008; devtools MUST be able to display membership and reasons. | Unit or property test (headless inspection); Headless golden display-list test | staged-1.0 | [SRC-C N-23, N-41] |

### 9.5 Group Operations API

#### 9.5.1 The group operation matrix

Group operations apply one operation to every member of a query or selection set, in document order, with per-target validation and failure isolation [SRC-C N-24, retained item 130]. They replace the legacy pattern of looping over `get_win_by_tag` results and mutating widgets ad hoc [SRC-A §39.2]. Execution semantics are uniform across all operations (AVUI-TAG-019): targets resolve to stable widget IDs in document order; each target is validated independently; a failure in one target never aborts or corrupts the others; and every operation returns a structured result — `{requested, applied, skipped, failed}` counts plus per-target records carrying the target address, a status code, and a message — which is the audit and telemetry hook for batch effects. When the initiator is an external agent through the control plane of [file 10], the operation additionally requires the matching scoped capability (mutation, provider execution, export, or inspection per [SRC-C D-32]); local imperative and declarative initiators operate under application authority.

**Table 9.8 — Group operation matrix**

| Operation | Target domain | Effect | Validation | Preconditions | Failure and reporting |
|---|---|---|---|---|---|
| Set property | Members declaring the named reactive property | Assigns the value through the property declaration, triggering its invalidation class per AVUI-STA-003 | Property exists on the target's type; value type-checks and passes the property's validation/normalization hooks | Target MOUNTED; value coercible | Per-target atomic: a target is fully applied or untouched; invalid targets excluded and reported |
| Show / hide / collapse | All members | Sets the visibility dimension to VISIBLE / HIDDEN / COLLAPSED | Value is one of the three visibility states | Target MOUNTED | Hiding the focused widget triggers deterministic focus relocation per [file 04, §5.6.2]; always total otherwise |
| Enable / disable | All members | Sets the enablement dimension; disabled widgets keep rendering but do not activate | Value is a valid enablement state | Target MOUNTED | Total; count-only reporting |
| Focus first eligible | Members in document order | Focuses the first member passing focus eligibility (mounted, effectively visible, enabled, available, in scope, focusable) | Eligibility predicate per [file 04, §5.6.1] (AVUI-FOC-002) | An active focus scope exists | No eligible member: focus unchanged, diagnostic `tag.group.no_eligible_focus`, result reports zero applied |
| Refresh providers | Providers bound to members | Requests a refresh per bound provider, honoring overlap and staleness policy of [file 06] | Provider is in a refreshable lifecycle state | None beyond binding existence | Per-provider errors reported; members without providers counted as skipped |
| Invoke command | All members | Invokes the named command once per target with per-target context (target address, member rank, set address) | Command registered; enablement predicate true, evaluated without executing per AVUI-CMD-002 | Capability grant when the initiator is external | Handler exceptions isolated per retained item 74; disabled targets reported with their enablement reason |
| Export models | Models bound to members | Exports via the export service and formats of [file 13] | Model is exportable; format supported; path policy passes | Export capability when external | Per-model failure isolation; formula-injection sanitization applies per DS:SEC-010 |
| Snapshot selected state | Declared persistence fields of members | Captures a snapshot fragment containing only fields declared opt-in in the widget's persistence-field declaration of [file 05, §6.1.1], serialized through the `avui.snapshot/v1` mechanism of [file 13] | Field declared with stable key and sensitivity; secrets never captured | None | Undeclared fields absent by construction, not by filtering after capture |
| Apply style class | All members | Adds a tag with provenance `code`; STYLE invalidation per [file 04, §5.5] | Tag passes §9.1.1 normalization and reserved-namespace rules; not a derived tag name | Target MOUNTED | Invalid tag rejected for the whole operation before any application; idempotent per member |
| Remove style class | All members | Removes the caller's own assignment of the tag; assignments by other authorities survive per AVUI-TAG-005 | Same as apply | Target MOUNTED | Idempotent; count-only reporting |
| Open filtered inspector | The set itself | Opens the devtools inspector filtered to set membership with reasons visible | Set address resolvable | Devtools/inspector capability enabled | Read-only; dangling members shown as such |

Two operations deserve explicit rationale. Batch property set validates per target rather than globally: a heterogenous set — the normal case for tag queries — would otherwise fail entirely because one member lacks the property, and all-or-nothing across targets would make partial failure unrecoverable mid-batch. Focus-first-eligible exists because "focus everything matching" is meaningless under the one-focus-target-per-scope invariant of [file 04, §5.6.1] (AVUI-FOC-001); the operation expresses the intent actually wanted — move keyboard focus into this group — and composes with show/enable in a single sequence.

**Table 9.9 — Normative requirements: group operations**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-019 | Group operations MUST resolve targets to stable widget IDs in document order, validate each target independently, isolate per-target failures, and return a structured result with `{requested, applied, skipped, failed}` counts and per-target records carrying address, status code, and message. | Unit or property test (mixed-validity batch; failure isolation) | staged-1.0 | [SRC-C N-24]; retained item 130 |
| AVUI-TAG-020 | Batch property set MUST validate the value against each target's property declaration before applying to that target, MUST apply per-target atomically, and MUST NOT require global homogeneity across the set. | Unit or property test (heterogeneous set) | staged-1.0 | [SRC-C N-24]; AVUI-STA-003 |
| AVUI-TAG-021 | Focus-first-eligible MUST select the first member in document order passing the focus-eligibility predicate of [file 04, §5.6.1]; when no member is eligible it MUST leave focus unchanged and emit a diagnostic. | Unit or property test (focus-traversal corpus); Headless golden display-list test | staged-1.0 | [SRC-C N-24] |
| AVUI-TAG-022 | Invoke-command MUST pass per-target context (target address, member rank, set address), MUST consult the enablement predicate without executing, and MUST isolate handler exceptions per retained item 74; externally initiated group operations MUST require the corresponding scoped capability per [file 10]. | Unit or property test (context capture, exception injection; control-plane capability grants) | staged-1.0 | [SRC-C N-24, D-32] |
| AVUI-TAG-023 | Export-models and snapshot-state operations MUST include only declared opt-in exportable/persistable fields, MUST exclude secrets by construction, and apply/remove style class MUST record provenance `code`, reject derived tag names, and trigger STYLE invalidation. | Unit or property test (field declarations, secret exclusion); Headless golden display-list test (restyle) | staged-1.0 | [SRC-C N-24]; D01:SER-001 analogue |

#### 9.5.2 Worked example: `*@prod,!deprecated`

An operator of a fleet-monitoring dashboard wants to mark every production panel that is not deprecated, refresh its data, and inspect the group. The combined selector `*@prod,!deprecated` is the tool [SRC-C retained item 129; SRC-B §7.2]. The walkthrough uses the headless conformance harness, so every step is reproducible.

1. **Compile and check the surface.** The selector parses as event-pattern `*` with tag query `prod,!deprecated`. Because the use is widget-targeting, the `*` event pattern is accepted (AVUI-TAG-012); the query compiles to AND(tag `prod`, NOT tag `deprecated`) under the precedence of §9.2.1.
2. **Create the frozen set.** `selections.freeze("quarantine-wave", "*@prod,!deprecated")` creates a frozen set so the batch operates on a fixed, auditable membership. The plan diagnostic shows driving term `prod` with 14 index candidates; the `!deprecated` residual removes 3; 11 members are recorded with stable IDs, ranks, addresses, and reasons (`tag:prod`). Set address: `avui://app/fleet/selection/quarantine-wave`; `revision` is 0.
3. **Apply the style class.** `apply_style_class` with tag `attention` validates once against §9.1.1 (open namespace, not derived), adds the tag with provenance `code` to all 11 members, and marks STYLE invalidation; the theme rule `.attention` — the class-selector form of the style surface of [file 04, §5.5.1], compiled through the same predicate core (AVUI-TAG-011) — now renders the panels with the attention treatment. Result: `{requested: 11, applied: 11, skipped: 0, failed: 0}`.
4. **Refresh providers.** `refresh_providers` resolves the providers bound to members: 8 members have bound providers and receive refresh requests under their overlap policies; 7 of those succeed, and one provider reports a failure — its bound widget is marked stale per [file 06] and the target is recorded as failed in the per-target records; the 3 members without a bound provider are counted as skipped. Every member is accounted for exactly once, so the counts are per-target and sum to the request count. Result: `{requested: 11, applied: 7, skipped: 3, failed: 1}`.
5. **Open the filtered inspector.** `open_inspector` opens the devtools inspector filtered to the set's 11 member IDs, each annotated with its membership reason; a member unmounted between capture and inspection would appear as dangling rather than vanish silently (AVUI-TAG-017).

Because the set is frozen, steps 3–5 operate on exactly the same 11 widgets even though the style-class application in step 3 changed the tree's tag contents; a live set would have re-resolved and the newly `attention`-tagged members would still match `prod,!deprecated`, but the frozen form is what makes the batch auditable and replayable in record/replay.

### 9.6 Tag Consumers and Compatibility

#### 9.6.1 One engine for all consumers

Tags are consumed by four surfaces, all served by the single compiled-matcher engine of §9.2 (AVUI-TAG-024) [SRC-C retained item 127]:

- **Styling.** Theme rules select targets through the style-selector surface of [file 04, §5.5.1]; tag predicates are the class-selector mechanism, so `apply style class` and theme authoring share one matching semantics.
- **Event routing.** Channel subscriptions use the combined selector of §9.2.3; the tag-query half is exactly this chapter's grammar [file 04, §5.6.9].
- **Inspector filtering, diagnostics, and devtools.** The inspector filter (§9.5.1), query-plan diagnostics (§9.3.1), and membership reasons (§9.4.1) all evaluate tag queries through the same index.
- **Testing.** Headless tests and golden display-list assertions locate subjects by tag query rather than by structural position, so tests survive re-layout; document-order determinism (AVUI-DOM-008) is what makes tag-located assertions stable.

The consequence for implementers is that one conformance corpus — selector truth tables, ordering goldens, bound-exceedance cases — verifies every consumer at once, and no consumer is permitted to grow private selector extensions.

#### 9.6.2 Legacy tag-operation mapping

The legacy operations are mapped to the new API as follows (AVUI-TAG-025), feeding the migration chapter of [file 15] [SRC-C retained item 128; SRC-A §39.2]:

**Table 9.10 — Legacy tag-operation mapping**

| Legacy operation | Legacy semantics | Replacement API | Migration notes |
|---|---|---|---|
| `get_win_by_tag(tag)` | Linear scan returning windows by tag | `app.query(tag-query)` or a named selection set (§9.4) | Served by the live index; use IDs for unique references per AVUI-DOM-007. |
| `wprint(y, x, text, *tags)` | Immediate coordinate printing into tagged windows | Update the bound Model or set the content property of the target Label/TextView; batch property set (§9.5.1) for groups | Direct coordinate printing is not an application API; content flows through models and bindings per [file 06]. |
| `show_win(tag)` / `hide_win(tag)` | Panel visibility toggle | Group visibility operation show/hide, or the reactive visibility property for single widgets | Focus-safe: hiding the focused widget triggers deterministic relocation per [file 04, §5.6.2]. |
| `move_win(tag, y, x)` | Panel repositioning | Layout property or Overlay placement; absolute placement remains the documented escape hatch | Parent layout owns ordinary positioning per [file 04, §5.4]. |
| `window_title(tag, title)` | Border title mutation | `Frame.title` property or view metadata; batch property set for groups | Decoration rendering is theme-controlled per [file 04, §5.5]. |
| Tag lists in AVUI2 YAML state files | Tags persisted as serialized component state | `tags:` key in `avui.app/v1` configuration; snapshots carry only declared fields | Config and snapshot are separate schemas per [file 13]; tag assignments from config carry `config` provenance. |

A compatibility shim may implement the legacy names, but it must delegate to the mechanisms above rather than reintroduce panel semantics, immediate-mode printing, or linear scans [SRC-A §4.3].

#### 9.6.3 Tag-scoped telemetry semantics

Complex agent harnesses fail in groups — a provider family goes stale, a panel family storms invalidations — so telemetry is aggregatable by tag query [SRC-C N-25]. This chapter owns the semantics; emission, storage, sampling, and export mechanics are owned by [file 13]. Four series are defined, each keyed by an active telemetry query: per-widget paint time attributed to the frame stage of [file 04, §5.2] (`frame.paint_ms`), provider errors attributed through the widget–provider binding (`provider.errors`), invalidations attributed to the invalidating widget and classified by invalidation class (`invalidations`), and event rates attributed to the target widget (`events`). Attribution is by membership at emission time: an event whose subject matches an active telemetry query increments that query's series. Overlapping queries each count independently — a widget tagged both `prod` and `agent:planner` contributes to both series — which is documented behavior, not double-counting, because each series answers a separate question.

Cardinality is bounded (AVUI-TAG-026): at most 32 telemetry queries are active per Application, each aggregated over fixed windows with counters only (no per-event buffering), so telemetry itself respects the bounded-everything principle and cannot become the memory hazard it exists to diagnose. Activating a telemetry query compiles it through §9.2.2 and binds it to the live index like any other query; deactivating discards the series. Series are queryable through the control plane of [file 10] and displayed by the devtools overlay of [file 13].

**Table 9.11 — Normative requirements: consumers, compatibility, and telemetry**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TAG-024 | Styling, event routing, diagnostics/devtools, and testing MUST consume tags through the single selector engine of §9.2; no consumer MAY introduce private selector syntax or semantics. | Specification review; Conformance parity suite (shared corpus across consumers) | core-1.0 | retained item 127; [RAT §5] |
| AVUI-TAG-025 | The legacy mapping of Table 9.10 MUST be normative for migration; a compatibility shim MAY implement legacy names but MUST delegate to the replacement mechanisms and MUST NOT reintroduce panel semantics, immediate-mode printing, or linear tag scans. | Specification review; Acceptance scenario run (migration fixtures of [file 15]) | staged-1.0 | retained item 128; [SRC-A §39.2] |
| AVUI-TAG-026 | Tag-scoped telemetry MUST attribute `frame.paint_ms`, `provider.errors`, `invalidations`, and `events` series to active telemetry queries by membership at emission time; at most 32 telemetry queries MUST be active per Application; aggregation MUST use bounded fixed-window counters with no per-event buffering; overlapping queries MUST count independently. | Unit or property test (attribution, overlap accounting); Soak, fuzz, or failure-injection run (RSS ceiling with telemetry active) | staged-1.0 | [SRC-C N-25] |

### 9.7 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 9 per outline §9 and ratifications: tag model (normalization, reserved namespaces, provenance, derived tags); tag query grammar with precedence, bounds, compilation, ordering, and reserved-selector diagnostics; shared bounded predicate core and combined selector syntax; live tag index with query-plan diagnostics; selection-set schema (Schema 9.1); group operation matrix (Table 9.8) with the `*@prod,!deprecated` worked example; legacy mapping (Table 9.10); tag-scoped telemetry semantics. | AVUI-TAG-003…026 | drafting stage / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: rebuilt the §9.2.1 grammar as declared ABNF with explicit whitespace rules, defined nonterminals, compact type selectors (`Table.metrics`, `Button:disabled`), the explicit `type:<name>` form, and deterministic atom disambiguation; added whole-query normalization; extended AVUI-TAG-010 with the normative tag-vs-type resolution (uppercase-leading atoms never degrade to tags); corrected legacy aliases to DS:SEC-009 (bounded-everything analogue) and DS:SEC-010 (formula-injection sanitization); fixed the §9.5.2 worked-example per-target counts (applied 7 + skipped 3 + failed 1 = requested 11) and replaced the invalid universal style selector with `.attention`; corrected focus references to [file 04, §5.6.1] (eligibility, one-target) keeping §5.6.2 for trapping/relocation, precedence references to §9.2.1, and the malformed combined-file citations to the precise owners [file 04, §5.2.1] and [file 05, §6.1.1]/[file 13]; imported the event-pattern grammar from [file 04, §5.6.9]; aligned Schema 9.1 provenance with the §9.1.1 closed set (control-plane-originated creation records `code`; external-agent origin stays in [file 10]); normalized all verification-method phrases to the [file 00, §1.3.1] registry; documented the consumed ID and type indexes (files 02/05); reconciled the tag-length bounds (single 64-character total); completed document control (last-change date) and the version-history format. | AVUI-TAG-003…026 (AVUI-TAG-010 statement extended; otherwise editorial) | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (16 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-TAG-003, AVUI-TAG-004, AVUI-TAG-006, AVUI-TAG-008, AVUI-TAG-009, AVUI-TAG-010, AVUI-TAG-011, AVUI-TAG-014, AVUI-TAG-015, AVUI-TAG-016, AVUI-TAG-018, AVUI-TAG-021, AVUI-TAG-023, AVUI-TAG-024, AVUI-TAG-025, AVUI-TAG-026 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
