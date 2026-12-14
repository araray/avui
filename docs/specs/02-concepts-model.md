## 3. Terminology and Conceptual Model

**Document control:** version `1.0.0-draft.2`; status: draft; master file `02-concepts-model.md` of the 17-file Markdown master set; depends on files 00 and 01; feeds files 03–16, which use this chapter's terms, state dimensions, coordinate conventions, identity rules, and address grammar without redefining them.

- **Last change:** 2026-12-14 — R4 wave-end ratification (AVUI-DOM-010/011 into the new §3.6 and Table 3.12); prior change 2026-08-25 — review revision pass 1 (see §3.7).
- **Change summary:** bound every RFC 2119 keyword to a requirement row or explicit cross-reference; corrected the widget address example to include a view scope; replaced the undecidable double-encoding prohibition with a one-pass codec rule plus a canonical comparison form; normalized legacy provenance aliases to `DS:*` / `D01:*`; completed document-control metadata; added Schema 3.1 classes `session` and `binding`, the allowed-chain Table 3.10, and seven new Table 3.9 address-class rows; folded the selector-resolution rule into AVUI-DOM-007 and the negative/zero-size geometry rule into AVUI-DOM-003; added AVUI-DOM-009, AVUI-STA-006, and AVUI-CTL-007. R4 wave-end ratification (2026-12-14): ratified two DESIGN 15 rows — AVUI-DOM-010 (application-owned view roots and overlay stack, per-View focus history and overlay roots, modal trapping, one damage event per View switch) and AVUI-DOM-011 (named view modes with typed unknown-name failure and bounded group sizes) — into the new §3.6 and Table 3.12; Version History renumbered §3.6 → §3.7.
- **Affected canonical requirement IDs:** AVUI-DOM-001…011; AVUI-API-001…002; AVUI-TAG-001…002; AVUI-STA-001…006; AVUI-CTL-003…007.
- **Reviewer / approver:** independent reviewer (revision pass 1) / approval pending Stage 4 integration review per [file 00, §1.3.2].

This chapter freezes the vocabulary and conceptual model that every later chapter cites normatively: the canonical object-model names and their compatibility aliases [SRC-C C-06, D-02], the geometry and coordinate conventions [SRC-C C-04], the identity, tag, and query rules (retained items 125–126), the orthogonal state dimensions and the approved state model [SRC-C D-18], and the control-object identity foundation that the protocol-neutral control plane builds upon [SRC-C N-47, N-48]. Runtime lifecycle state machines are owned by [file 03]; the full tag algebra by [file 08]; the control-plane operation envelope by [file 10]. This chapter defines names and invariants only; it does not restate their mechanism requirements. Requirement tables in this chapter use the mandatory five-field row format of [file 00, §1.1.4].

### 3.1 Canonical Object Model and Naming

#### 3.1.1 Canonical names and responsibilities

The canonical vocabulary has two layers: the nine object-model names ratified by correction C-06 and decision D-02 [SRC-C], and eight pipeline and service terms — Binding, Canvas, Cell, DisplayList, DamageSet, FocusManager, Theme, Registry — inherited from the source drafts because later chapters require them; the per-term provenance column of Table 3.1 records which layer each term belongs to. Every normative statement, public API, schema key, and diagnostic message in files 00–16 uses these names and no other (AVUI-DOM-001). Table 3.1 defines each term with its single-paragraph responsibility.

**Table 3.1 — Canonical object-model terms**

| Canonical term | Responsibility | Provenance |
|---|---|---|
| **Application** | The top-level object that owns the Backend, the mounted View roots and Overlay stack, the ID index, the runtime queue, the FocusManager, the command router, providers, the Binding engine, the Theme resolver, diagnostics, and the cancellation scope. An Application is constructed without touching the terminal; terminal acquisition happens only through explicit startup. Multiple Applications may coexist in one process; there is no singleton. | [SRC-C C-06, D-02]; [SRC-A §11.1] |
| **View** | A logical top-level page of an Application with its own focus history, scroll/selection state, and optional route identity. At most one View is active at a time within an Application's presentation scope; a View may be composed beneath the Overlay stack. The warmth/isolation state machine of a View (`ACTIVE`/`AVAILABLE`/`UNAVAILABLE`/`INACTIVE`/`WIP`/`TERMINATED` when isolation is enabled, the simplified three-state machine otherwise) is specified in [file 03, §4.3.2]. | [SRC-C C-06, D-02]; [RAT §6] |
| **Overlay** | A layered subtree composed above normal View content — dialogs, menus, tooltips, notifications, drag previews, modal dimming — with its own modality, anchoring, placement, dismissal, and z-order policy. Overlays are ordinary Widget subtrees under an overlay stack, not a separate windowing system. | [SRC-C C-06, D-02]; [SRC-A §13.2] |
| **Widget** | The base node of the retained UI tree: identity, lifecycle hooks, reactive properties, style participation, event and command handlers, layout participation, deterministic paint into a bounded region, and semantic metadata. A mounted Widget has exactly one parent; multi-mount is forbidden and reparenting is an explicit runtime operation. | [SRC-C C-06, D-02]; [SRC-A §13.1] |
| **Container** | A Widget whose primary responsibility is child ownership and layout policy (stack, dock, scroll, flex, grid, tabs, split). Containers carry no special rendering privilege; they paint through the same bounded Canvas surface as any Widget. | [SRC-C C-06, D-02] |
| **Provider** | A lifecycle-managed producer of data or events — static, callable, timer, file, process/command, system, stream, or combined — independent of widget rendering, with an explicit state machine and freshness semantics. The provider contract, parsers, buffers, and backpressure chain are owned by [file 06]. | [SRC-C C-06, D-02]; [SRC-A §20.2–20.3] |
| **Model** | An observable, serializable value container consumed through Bindings: scalar/object, keyed list, selection, tree, table with column metadata, or bounded append-only stream. Models hold application/domain state; widgets hold interaction state; the two are never conflated. | [SRC-C C-06, D-02]; [SRC-A §14.1] |
| **Binding** | A declared relationship mapping a Model or Provider sample onto a Widget property (or back), with direction, transform chain, null policy, error policy, and coalescing. Bindings replace the legacy runner's `setattr` wiring. Inherited term; not part of the C-06 name set. | [SRC-A §20.9] |
| **Command** | A semantic, namespaced action (`app.quit`, `view.next`, `table.sort`) with typed arguments, an enablement predicate queryable without execution, and a handler that may be synchronous or asynchronous. Commands decouple intent from gesture; keyboard, pointer, palette, declarative action, and external-agent invocation converge on the same Command. | [SRC-C C-06, D-02]; [SRC-A §15.1] |
| **Backend** | The adapter that converts normalized framework operations into terminal-specific initialization, input decoding, cell output, cursor control, and capability discovery. Widget and layout code never observes Backend handles, curses objects, or raw control sequences. | [SRC-C C-06, D-02]; [SRC-A §12.2; SRC-C C-07] |
| **Canvas** | The backend-neutral two-dimensional grid of Cells produced by painting the widget tree. Widgets paint only through a bounded, clipped Canvas view; they never perform backend I/O. Inherited term; not part of the C-06 name set. | D01:REN-002; [SRC-C C-07] |
| **Cell** | The atomic rendered unit: one terminal display column carrying a grapheme cluster or continuation marker, display width in {0, 1, 2}, resolved style, and optional metadata. A wide grapheme occupies a lead Cell plus a continuation Cell; painting over either half clears both. Inherited term; not part of the C-06 name set. | DS:RENDER-020 |
| **DisplayList** | The serializable, backend-neutral description of one committed frame: styled cell runs with absolute positioning. The DisplayList is a pure function of (view models, geometry, resolved styles, capabilities) and is the primary golden-test artifact. Inherited term; not part of the C-06 name set. | DS:ARCH-002; D01:REN-002 |
| **DamageSet** | The bounded set of screen-rectangles requiring repainting in the next frame, in screen coordinates after clipping. Damage accounting and the collapse rules are owned by [file 04]; the term here names the artifact that invalidation produces. Inherited term; not part of the C-06 name set. | [SRC-B §4.2] |
| **FocusManager** | The centralized service that owns keyboard-focus state per scope, eligibility evaluation, traversal order, deterministic relocation, and the single effective terminal cursor. No Widget owns global focus state. Inherited term; not part of the C-06 name set. | [SRC-A §16] |
| **Theme** | A reusable, versioned set of semantic style tokens and rules resolved through the documented cascade. Themes select glyph sets by capability and guarantee a non-color indicator for every color-distinguished state. Inherited term; not part of the C-06 name set. | DS:THEME-001/003 |
| **Registry** | A typed registry of named factories — widgets, providers, commands, transforms, themes, backends, exporters — each entry carrying a stable external name, version, optional configuration schema, capabilities, and origin. YAML type names resolve only through a Registry; they never cause arbitrary module import. Inherited term; not part of the C-06 name set. | [SRC-A §24] |

The names above are complete for normative use. Terms from the source drafts that do not appear in Table 3.1 — *screen*, *window*, *component*, *data source*, *render arbiter* — are legacy vocabulary governed by §3.1.2.

**Table 3.2 — Normative requirements: canonical naming**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOM-001 | All normative text, public APIs, configuration schemas, and diagnostic messages in files 00–16 MUST use the canonical names of Table 3.1 (Application, View, Overlay, Widget, Container, Provider, Model, Binding, Command, Backend, Canvas, Cell, DisplayList, DamageSet, FocusManager, Theme, Registry). | Specification review; Unit or property test (terminology lint over the master set) | core-1.0 | [SRC-C C-06, D-02] |
| AVUI-DOM-002 | The compatibility aliases of Table 3.3 MUST be confined to documentation, migration tooling, and optional compatibility layers; they MUST NOT appear in new normative requirement statements, schema keys, or public API names. | Specification review; Unit or property test (schema/API surface lint) | core-1.0 | [SRC-C C-06, D-02]; [SRC-A §13.6] |
| AVUI-DOM-009 | A compatibility layer MAY expose legacy names, but every exposed alias MUST delegate to the canonical object model; alias implementations that fork semantics MUST NOT be shipped. | Specification review; Unit or property test (compatibility-shim delegation) | core-1.0 | [SRC-C C-06, D-02]; [SRC-A §13.6] |

#### 3.1.2 Compatibility aliases

The aliases in Table 3.3 exist so that readers of the source drafts and migration tooling can map legacy vocabulary onto the canonical model. An alias is a many-to-one or context-dependent mapping, which is exactly why it is forbidden in new normative text: "Window" alone does not say whether a View, a framed Container, or an Overlay is meant (AVUI-DOM-002) [SRC-C C-06].

**Table 3.3 — Compatibility alias mapping (documentation and migration only)**

| Legacy / alias term | Canonical equivalent | Context rule |
|---|---|---|
| `Screen` | `View` | Direct alias; the legacy drafts used "screen" to avoid collision with `curses.window` [SRC-B; SRC-C C-06]. |
| `Window` (full-screen) | `View` | A legacy full-screen window maps to a View or framed root Container. C-06 names "Frame" as one resolution of this alias; this specification realizes the frame as a framed root Container rather than a distinct canonical class, so no `Frame` term appears in Table 3.1 [SRC-A §13.6]. |
| `Window` (floating/panel-backed) | `Overlay` or positioned framed `Container` | Decided by whether the surface lived in the overlay layer or the layout tree [SRC-A §13.6]. |
| `Component` | `Widget` | Direct alias; the legacy component contract (measure/arrange/paint/handlers) carries over to Widget [SRC-B; SRC-A §13.2]. |
| `DataSource` | `Provider` | Direct alias; `CommandDataSource` maps to the process (command) Provider kind [SRC-C C-06]. |
| `Source` | `Provider` | DS-era alias; the config key `source:` may be retained as a documented alias for `provider:` [SRC-B §6]. |
| Render arbiter | UI runtime (single-writer context) | Same concept; "arbiter" is retained only where optional process isolation is discussed [file 03, §4.2]. |

A compatibility layer may expose legacy names, but every such name delegates to the canonical object model (AVUI-DOM-009) [SRC-A §13.6]; alias implementations that fork semantics are forbidden.

### 3.2 Geometry and Coordinate Conventions

#### 3.2.1 Named geometry structs

Public geometry uses two named structs: `Point{x, y}` and `Size{width, height}`, with `x` growing rightward and `y` growing downward, both in display cells [SRC-C C-04]. A rectangle combines them as `{origin: Point, size: Size}` and is always half-open: `[x, x + width)` by `[y, y + height)` (AVUI-DOM-003). The terminal aliases `row = y` and `col = x` are documentation and configuration conveniences only — prose may say "row 3, col 10" when speaking to terminal practitioners, but no public API field is named or ordered positionally after the curses convention. Display cells, not bytes or code points, are the unit of layout: a grapheme may occupy zero, one, or two display cells, and text measurement does not equate string length with display width (AVUI-DOM-005). Negative resolved dimensions are invalid, and zero-sized widgets are neither painted nor hit-tested (AVUI-DOM-003) [SRC-A §8.2].

#### 3.2.2 Configuration keys and normalization

Declarative configuration accepts either terminal-style keys `{row, col, rows, cols}` or Cartesian keys `{x, y, width, height}` for placement and extent (AVUI-DOM-004) [SRC-C C-04]. Both spellings normalize at validation time to the single internal `Point`/`Size` model of §3.2.1; the normalized form is what the inspector, the `config normalize` CLI command, and all downstream chapters observe. Mixing the two spellings inside one object — for example `{row: 0, width: 20}` — is a validation error with a source location, never a silent precedence rule. The normalization rule and error format are owned by [file 07]; this chapter fixes the key sets and the single-model guarantee.

#### 3.2.3 Index domains for text positions

Text positions occur in four distinct index domains — byte offset, UTF-8 code point, grapheme cluster, and display cell — and confusing them is a historical source of cursor drift, selection corruption, and wide-grapheme splitting [SRC-C D-23]. Table 3.4 defines the domains.

**Table 3.4 — Coordinate and index conventions**

| Convention | Domain / fields | Unit | Rules |
|---|---|---|---|
| Point | `Point{x, y}` | display cells | `x` rightward, `y` downward; aliases `col = x`, `row = y` for docs/config only. |
| Size | `Size{width, height}` | display cells | Non-negative; aliases `cols = width`, `rows = height` for docs/config only. |
| Rect | `{origin: Point, size: Size}` | display cells | Half-open on both axes. |
| Byte-offset index | offset into the UTF-8 encoding | bytes | Storage and serialization domain; never a cursor or selection domain by itself. |
| Code-point index | offset into the Unicode code-point sequence | UTF-8 code points | Stable across encodings; still splits grapheme clusters, so insufficient for cursor motion. |
| Grapheme index | offset into the extended grapheme cluster sequence (UAX #29) | grapheme clusters | Cursor/selection semantics domain: caret motion, deletion, and selection boundaries operate on whole clusters. |
| Display-cell index | offset into the laid-out cell sequence | display cells | Hit-testing, painting, and terminal-cursor domain; a wide grapheme spans two adjacent cell indices. |

Every public API that accepts or returns a text position — cursor position, selection range, insertion point, scroll offset into text, hit-test result into text content — declares which of the four domains it uses, in its type or parameter name (for example `cursor_grapheme`, `selection_cells`), per AVUI-API-001 [SRC-C D-23]. A byte-offset-only cursor design is forbidden (AVUI-API-002) because it cannot represent cluster-safe carets and forecloses future bidirectional support (non-goal status in [file 01, §2.1.3]); conversions between domains are never implicit (AVUI-API-001), because byte↔cluster↔cell conversion requires the text content and the capability profile and is therefore an explicit, potentially failing operation owned by [file 04, §5.3].

**Table 3.5 — Normative requirements: geometry and index domains**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOM-003 | Public geometry MUST be expressed through the named structs `Point{x, y}` and `Size{width, height}` with half-open rectangles; public APIs MUST NOT accept or return bare positional tuples whose field order is ambiguous; negative resolved dimensions MUST be rejected as invalid; zero-sized widgets MAY exist but MUST NOT be painted or hit-tested. | API surface inspection; Unit or property test (rect algebra) | core-1.0 | [SRC-C C-04]; [SRC-A §8.2] |
| AVUI-DOM-004 | Configuration MUST accept `{row, col, rows, cols}` or `{x, y, width, height}` and normalize to the single internal Point/Size model at validation time; mixing the two key sets within one object MUST be a validation error. | Schema validation test | core-1.0 | [SRC-C C-04] |
| AVUI-DOM-005 | Text measurement and layout MUST operate in display cells; string length in bytes or code points MUST NOT be used as display width. | Unit or property test (Unicode stress corpus) | core-1.0 | [SRC-A §8.2]; DS:RENDER-021 |
| AVUI-API-001 | Every public API carrying a text position (cursor, selection, insertion point, hit-test) MUST declare its index domain from Table 3.4 in its type or parameter name, and MUST NOT convert between domains implicitly. | Specification review (API surface inspection); Unit or property test (conformance corpus) | core-1.0 | [SRC-C D-23] |
| AVUI-API-002 | A byte-offset-only cursor or selection design MUST NOT be introduced in any public API. | Specification review (API surface inspection) | core-1.0 | [SRC-C D-23] |

### 3.3 Identity, Tags, and Paths

#### 3.3.1 Identity rules

Every mounted Widget has a stable identity within its Application. Three kinds of identity exist and are not interchangeable (retained item 125):

1. **Explicit IDs.** Application-assigned or config-assigned identifiers, unique per Application across all mounted roots. Uniqueness is verified at mount and at configuration validation; a duplicate ID is a construction error naming both claimants and their provenance (AVUI-DOM-006). IDs are the only identity form suitable for durable external references, persistence, and control-plane capability grants (§3.5); explicit selectors (§3.3.2) are valid for ephemeral queries and operations but are resolved to stable IDs before persistence, snapshot capture, or capability grants (AVUI-DOM-007).
2. **Tags and classes.** Non-unique namespaced labels attached to any number of widgets, used for queries, styling, event routing, diagnostics, testing, and group operations (retained items 127–130). Tags are elevated to a first-class algebra in [file 08] [SRC-C C-10, D-13]; this chapter fixes only their identity semantics.
3. **Structural paths.** Positions derived from the tree — for example `view/dashboard/child[3]` — used for diagnostics and debugging. Paths change under re-layout, reordering, and reparenting, so they are never accepted where a stable reference is required: external references, snapshots, and control-plane addresses use explicit IDs or explicit selectors resolved to IDs, never paths (AVUI-DOM-007; retained item 125).

The Application maintains an ID index over mounted widgets; unmounting invalidates references resolved through it (the `WidgetRef` semantics of [SRC-A §13.2]).

#### 3.3.2 Query determinism

Queries by ID, type, tag, or scoped selector return results in deterministic document order — the preorder traversal of the mounted tree with overlay subtrees ordered by the overlay stack — so that identical trees always produce identical result sequences (AVUI-DOM-008; retained item 126). Determinism is a correctness property, not an implementation nicety: golden tests, record/replay, group operations, and the control plane all depend on repeatable ordering. Scoped queries (`view.query("Table.metrics")`) restrict the search subtree but keep document order within it. ID lookup returns at most one result by the uniqueness rule of §3.3.1; tag, type, and selector queries return zero or more. The full predicate algebra — composition operators, complexity bounds, compiled matchers, and selection sets — is owned by [file 08] per [RAT §5]; query semantics defined there preserve the document-order guarantee defined here (AVUI-DOM-008).

#### 3.3.3 Reserved namespaces and provenance

The tag namespace `user.*` is reserved for applications: the framework never assigns, emits, styles, or matches framework-internal tags beneath it (AVUI-TAG-001), guaranteeing forward compatibility for user-defined taxonomies [SRC-C N-20; DS:EVT-002]. Framework-reserved namespaces (for example `sys.*` for framework-assigned tags) are enumerated in [file 08]; all other namespaces are open.

Every ID and tag carries provenance recording which authority assigned it — config, code, theme, or plugin (AVUI-TAG-002) [SRC-C N-20]. Provenance serves three purposes: conflict diagnostics name the responsible source; group operations and styling can filter or audit by origin; and snapshot/restore can distinguish config-assigned identity (restorable) from plugin-assigned identity (revalidated against the plugin's current version). Provenance is metadata, not a tag, and is itself queryable through the tag algebra of [file 08].

**Table 3.6 — Normative requirements: identity, tags, and queries**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOM-006 | Widget IDs MUST be unique per Application across all mounted roots; duplicate IDs MUST be rejected at construction/validation with a diagnostic naming both claimants and their provenance. | Unit or property test; Schema validation test | core-1.0 | retained item 125 |
| AVUI-DOM-007 | Tags and classes MUST be non-unique labels; structural paths MAY be used for diagnostics but MUST NOT be accepted as stable references in persistence, external references, or control-plane addressing; explicit selectors MAY be used for ephemeral queries and operations but MUST be resolved to stable IDs before persistence, snapshot capture, or capability grants. | Specification review; API surface inspection | core-1.0 | retained item 125 |
| AVUI-DOM-008 | Queries by ID, type, tag, or scoped selector MUST return results in deterministic document order; identical trees MUST produce identical result sequences. | Unit or property test; Headless golden display-list test | core-1.0 | retained item 126 |
| AVUI-TAG-001 | The `user.*` tag namespace MUST be reserved for applications; the framework MUST NOT assign or emit tags beneath it. | Unit or property test; Specification review (namespace lint over framework tag assignments) | core-1.0 | [SRC-C N-20]; DS:EVT-002 |
| AVUI-TAG-002 | Every ID and tag MUST carry provenance identifying its assigning authority (config, code, theme, or plugin), and this provenance MUST be exposed in diagnostics and queryable through the tag algebra of [file 08]. | Unit or property test; Specification review (inspector conformance check) | staged-1.0 | [SRC-C N-20, C-10] |

### 3.4 State and Reactivity Model

#### 3.4.1 Orthogonal state dimensions

The legacy drafts mixed lifecycle, visibility, availability, and selection concepts into single enums; that mixing is an explicitly rejected defect [SRC-A §5.4, §14.2]. The approved model treats state as a set of orthogonal dimensions: each widget (and, with the analogous rule, each view, overlay, provider, and command) has exactly one value in each applicable dimension at any time, and no dimension value implies a value in another dimension. The interaction row of Table 3.7 is a family of named per-widget-type dimensions rather than a single shared dimension: a widget type declares zero or more interaction dimensions, and each declared dimension holds exactly one of its declared values. Table 3.7 defines the dimensions.

**Table 3.7 — Orthogonal state dimensions**

| Dimension | Representative values | Semantics and cross-dimension rules |
|---|---|---|
| Lifecycle | `UNMOUNTED`, `MOUNTED`, `DISPOSING`, `DISPOSED` | Structural membership in the tree; gates every other dimension's observability. Owned by [file 05] with the widget lifecycle hooks of the common widget contract. |
| Visibility | `VISIBLE`, `HIDDEN`, `COLLAPSED` | `HIDDEN` participates in layout but is not painted, hit-tested, or focusable; `COLLAPSED` consumes no layout space. Visibility never implies enablement or availability [SRC-A §14.2]. |
| Enablement | `ENABLED`, `DISABLED` | A disabled widget may remain visible and focusable-ineligible; it does not activate its normal actions. Enablement is independent of visibility and availability. |
| Availability | `AVAILABLE`, `UNAVAILABLE`, `LOADING`, `ERROR` | Whether the widget's function or data is currently usable; carries the freshness presentation contract (normal/dim/indicator/placeholder) owned by [file 06]. Availability of a view's *warmth/isolation* lifecycle (`ACTIVE`/`WIP`/… per [RAT §6]) is a view-level machine in [file 03, §4.3.2], not this widget dimension. |
| Focus | `UNFOCUSED`, `FOCUSED`, `FOCUS_WITHIN` | Derived solely from the FocusManager; never settable directly by widgets. `FOCUS_WITHIN` applies to ancestors of the focused widget [SRC-A §16]. |
| Interaction | widget-specific: `PRESSED`, `SELECTED`, `EXPANDED`, `EDITING`, `CHECKED`, … | A family of per-widget-type dimensions defined in [file 05]; a widget type declares zero or more named interaction dimensions, each holding exactly one of its declared values. |
| Derived render state | resolved style, measured size, arranged rect, clip region, cached fragments | Computed by the pipeline from the other dimensions plus geometry and theme; read-only to widgets, invalidated rather than assigned [SRC-A §14.1]. |

Mixed or ambiguous state enums — one enumeration whose values span more than one row of Table 3.7 — are forbidden in public APIs and in configuration (AVUI-STA-001), because they make valid combinations inexpressible and invalid combinations representable. Pseudo-states used by style selectors (`:focus`, `:disabled`, `:selected`, …) are projections of these dimensions for matching purposes only; they introduce no new state storage.

#### 3.4.2 Approved state model

The approved model is **local reactive properties plus an optional unidirectional store** (AVUI-STA-002) [SRC-C D-18]. A reactive property is a typed widget value whose changes are observed by the runtime; its declaration specifies value type and default, optional validation/normalization, an equality/change-detection policy, an invalidation class, serialization and configuration eligibility, and optional observer hooks (AVUI-STA-003) [SRC-A §14.3]. Assigning a property never performs terminal output; it marks the declared invalidation class (`SEMANTICS`, `PAINT`, `STYLE`, `ARRANGE`, `MEASURE`, `TREE`, `FULL`, defined in [file 04]) and lets the runtime schedule the affected work. Multiple related changes should be expressed as one transaction so observers and rendering see the committed result, not intermediate states [SRC-A §14.5].

Applications that want centralized state may use the optional unidirectional store — action → reducer → new immutable state → selectors → bindings → widgets [SRC-A §14.7] — which composes with, and never replaces, local widget state. Two alternatives are explicitly rejected (AVUI-STA-002) [SRC-C D-18]: a **global-store-only** design, which forces trivial interaction details through a single reducer and couples unrelated widgets; and a **manual-invalidation-only** design, which pushes dependency tracking onto application authors and reintroduces the stale-frame defect class the reactive model exists to eliminate.

#### 3.4.3 State mutation rules

Mutations of mounted reactive state occur only on the runtime queue or through scoped tasks owned by an application, view, widget, provider, or command scope (AVUI-STA-004) [SRC-A §14.6; SRC-C C-03]. Concretely:

- Provider callbacks arriving from worker threads or executors post messages to the runtime queue rather than assigning widget properties directly, and widgets do not own unmanaged threads that touch UI state (AVUI-STA-004) [SRC-A §13.3, §14.6].
- Mutating state during paint is forbidden: `paint()` and `measure()` are pure, and the runtime detects and diagnoses mutation during paint rather than allowing render loops (AVUI-STA-005) [SRC-A §14.6].
- Derived state is cached only with explicit invalidation dependencies, an equal normalized assignment does not invalidate by default, and observer reentrancy is bounded and cycle-detected (AVUI-STA-006) [SRC-A §14.6].
- Computed values declare dependencies or execute through the Binding engine, and cyclic dependency graphs are detected with an actionable dependency-path diagnostic (AVUI-STA-006) [SRC-A §14.8].

These rules are the state-level expression of the single-writer invariant (principle P-1 in [file 01, §2.1.2]); their enforcement machinery — queue, scoped tasks, thread-identity assertions — is owned by [file 03, §4.2].

**Table 3.8 — Normative requirements: state and reactivity**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-STA-001 | Widget, view, overlay, provider, and command state MUST be modeled as the orthogonal dimensions of Table 3.7; mixed or ambiguous state enums spanning more than one dimension MUST NOT appear in public APIs or configuration. | Specification review; API surface inspection | core-1.0 | [SRC-A §14.2, §5.4]; D01:STA-010; [SRC-C D-18] |
| AVUI-STA-002 | The state model MUST be local reactive properties plus an optional unidirectional store; a global-store-only design and a manual-invalidation-only design MUST NOT be adopted as the framework model. | Specification review | core-1.0 | [SRC-C D-18] |
| AVUI-STA-003 | A reactive property declaration MUST specify value type and default, change-detection policy, and invalidation class, and SHOULD specify validation/normalization, serialization eligibility, and observer hooks; assignment MUST NOT perform terminal output directly. | Unit or property test (paint-purity conformance) | core-1.0 | [SRC-A §14.3]; [SRC-C D-18] |
| AVUI-STA-004 | Mounted reactive state MUST be mutated only on the runtime queue or through scoped tasks; provider callbacks from other threads MUST post messages, and widget-owned background mutation of render state MUST NOT occur. | Unit or property test (thread-identity assertion in debug/test builds) | core-1.0 | [SRC-A §14.6]; [SRC-C C-03]; retained item 14 |
| AVUI-STA-005 | State mutation during `paint()` or `measure()` MUST be detected and diagnosed by the runtime; `paint()` and `measure()` MUST be pure (paint-twice-identical and state-digest checks). | Unit or property test (paint-twice-identical, state digest) | core-1.0 | DS:CMP-005; D01:STA-008 |
| AVUI-STA-006 | Derived state SHOULD be cached only with explicit invalidation dependencies; assigning an equal normalized value SHOULD NOT trigger invalidation by default; observer reentrancy MUST be bounded and cycle-detected; cyclic computed-dependency graphs MUST be detected and diagnosed with an actionable dependency path. | Unit or property test (invalidation accounting, cycle injection) | core-1.0 | [SRC-A §14.6, §14.8]; [SRC-C D-18] |

### 3.5 Control-Object Identity Foundation

#### 3.5.1 Addressable objects

The protocol-neutral control plane of [file 10] requires that every controllable object be nameable independently of the protocol used to reach it [SRC-C N-47, D-28]. Accordingly, every instance of an addressable object class — application, session, view, overlay, widget, provider, model, binding, command, selection set, tag, snapshot, approval, diagnostic, and semantic tree — receives a stable scoped address conforming to Schema 3.1 and the allowed chains of Table 3.10 (AVUI-CTL-003, AVUI-CTL-007), of the representative form `avui://app/{app}/view/{view}/widget/{id}` [SRC-C N-48]. Addresses are built from the stable IDs of §3.3.1, never from structural paths, so an address denotes the same object across re-layout, reordering, and reparenting. This chapter owns the grammar, the allowed chains, and the stability rules; the versioned operation envelope (methods, side-effect levels, capabilities, idempotency, timeouts, result schemas) is owned by [file 10] and is deliberately out of scope here.

Traceability note: the N-47 control-plane object list names sessions and bindings, while the ratified addressable-class list of [RAT §3] does not mention them explicitly. This chapter includes the `session` and `binding` classes in Schema 3.1 and Table 3.10 so that [file 10] does not extend the grammar unilaterally; if [file 10] concludes that either class is not externally addressable, the class is deprecated through the process of [file 00, §1.1.3] rather than silently dropped.

**Table 3.9 — Identity and addressing scheme**

| Object class | Identity basis | Address form (informative) | Stability |
|---|---|---|---|
| Application | application ID (config `application.id` or runtime-assigned) | `avui://app/{app}` | Stable for the run; cross-run stability requires a deterministic configured ID. |
| Session | session ID (runtime-assigned or configured) | `avui://app/{app}/session/{session}` | Stable for the session lifetime; expires when the session ends. |
| View | view ID, unique per Application | `avui://app/{app}/view/{view}` | Survives activation switches and warmth transitions. |
| Overlay | overlay ID within its Application | `avui://app/{app}/overlay/{overlay}` | Survives z-order changes; expires on dismissal. |
| Widget | widget ID, unique per Application (§3.3.1) | `avui://app/{app}/view/{view}/widget/{id}` (overlay-hosted widgets use their overlay scope) | Survives re-layout, reordering, reparenting; expires on unmount. |
| Provider | provider ID, unique per Application | `avui://app/{app}/provider/{provider}` | Survives provider restarts within the run. |
| Model | model ID, unique per Application | `avui://app/{app}/model/{model}` | Stable for the run while the model is registered; expires on model disposal. |
| Binding | binding ID, unique per Application | `avui://app/{app}/binding/{binding}` | Survives transform re-evaluation; expires when the binding is removed. |
| Command | namespaced command name from the Registry | `avui://app/{app}/command/{name}` | Stable while registered. |
| Selection set | selection-set ID (named live or frozen sets, [file 08]) | `avui://app/{app}/selection/{set}` | Live sets track membership; frozen sets are immutable snapshots of membership. |
| Tag | namespaced tag name (percent-encoded; `agent:planner` appears as `agent%3Aplanner`) | `avui://app/{app}/tag/{tag}` | Tag names do not expire; the address denotes the tag as a queryable and stylable entity, not its current membership. |
| Snapshot | snapshot ID assigned by the snapshot mechanism of [file 13] | `avui://app/{app}/snapshot/{snapshot}` | Immutable once committed; expires on retention-policy eviction. |
| Approval | approval-request ID | `avui://app/{app}/approval/{approval}` | Valid from request until decision, cancellation, or timeout; decided approvals remain immutable records until audit retention evicts them ([file 13]). |
| Diagnostic | diagnostic-record ID | `avui://app/{app}/diagnostic/{diagnostic}` | Immutable once recorded; expires with diagnostics-buffer retention ([file 13]). |
| Semantic tree | derived from a view's widget tree | `avui://app/{app}/semantree/{view}` | Read-only projection tracking the source view; expires when the view terminates. |

Two consequences follow. First, because widgets are addressed within a view or overlay scope yet IDs are unique per Application, the scope segments disambiguate *where* the object is reachable; the terminal `{id}` segment alone determines *which* object is denoted. Second, addresses are run-scoped: they survive re-layout and tree mutation, and they survive application restart only when the application assigns deterministic IDs (config-assigned IDs) and restores them through the snapshot mechanism of [file 13] (AVUI-CTL-005). Control-plane clients therefore treat addresses as renewable capabilities, not as durable foreign keys.

#### 3.5.2 Address grammar schema and stability rules

Schema 3.1 is the normative `avui://` address grammar; Table 3.10 restricts it to the legal class chains. Identifiers containing characters outside the unreserved set — including `/`, `%`, whitespace, or non-ASCII text — are representable because each path segment is the percent-encoded UTF-8 form of the underlying ID, following RFC 3986 percent-encoding rules; a literal `/` inside an ID encodes as `%2F` and a literal `%` as `%25`, so segment boundaries are always unambiguous. The codec contract is decidable and one-pass (AVUI-CTL-004): producers percent-encode each segment exactly once; consumers decode exactly once, accept uppercase and lowercase percent hex, and reject malformed percent sequences, non-UTF-8 octets, and the reserved segments `.` and `..`. Consumers never infer double encoding from `%` sequences that remain after one decode — an ID may legitimately contain literal percent signs. Two addresses are equivalent if and only if their canonical comparison forms — decode once, then re-encode canonically with minimal encoding of non-unreserved octets and uppercase hex — are byte-identical.

**Schema 3.1 — Control-object address grammar (normative)**

```text
address        = "avui://" app-scope *( "/" class-segment )
app-scope      = "app/" segment
class-segment  = class "/" segment
class          = "session" / "view" / "overlay" / "widget" / "provider"
               / "model" / "binding" / "command" / "selection" / "tag"
               / "snapshot" / "approval" / "diagnostic" / "semantree"
segment        = 1*( unreserved / pct-encoded )
               ; the segments "." and ".." are reserved and invalid
unreserved     = ALPHA / DIGIT / "-" / "." / "_" / "~"
pct-encoded    = "%" HEXDIG HEXDIG
               ; percent-encoded UTF-8 octets (RFC 3986);
               ; producers use uppercase hex, consumers accept either case
```

The unrestricted repetition `*( "/" class-segment )` intentionally over-generates; Table 3.10 is the normative constraint that selects the legal chains.

**Table 3.10 — Allowed address chains (normative)**

| Object class | Legal chain after `avui://app/{app}` | Chain notes |
|---|---|---|
| Application | (bare app scope, no class segment) | `avui://app/{app}` |
| Session | `session/{session}` | Attaches directly to the app scope. |
| View | `view/{view}` | Attaches directly to the app scope. |
| Overlay | `overlay/{overlay}` | Attaches directly to the app scope. |
| Widget | (`view/{view}` or `overlay/{overlay}`), then `widget/{id}` | The only class with a mandatory parent scope segment. |
| Provider | `provider/{provider}` | Attaches directly to the app scope. |
| Model | `model/{model}` | Attaches directly to the app scope. |
| Binding | `binding/{binding}` | Attaches directly to the app scope. |
| Command | `command/{name}` | Attaches directly to the app scope. |
| Selection set | `selection/{set}` | Attaches directly to the app scope. |
| Tag | `tag/{tag}` | Attaches directly to the app scope. |
| Snapshot | `snapshot/{snapshot}` | Attaches directly to the app scope. |
| Approval | `approval/{approval}` | Attaches directly to the app scope. |
| Diagnostic | `diagnostic/{diagnostic}` | Attaches directly to the app scope. |
| Semantic tree | `semantree/{view}` | The segment denotes the source view of the projection. |

No class segment appears more than once in an address, and with the exception of the widget chain every class attaches directly to the application scope. Chains not listed in Table 3.10 — for example `provider/x/widget/y` or `view/a/view/b` — are invalid even though they parse under the unrestricted repetition of Schema 3.1 (AVUI-CTL-007).

Stability and validity rules:

1. **Derivation.** Address segments are derived from stable IDs or registered names, never from structural paths or z-order positions (§3.3.1; AVUI-CTL-003).
2. **Lifetime.** An address is valid from the object's construction (or registration, for commands) until the per-class expiry condition of Table 3.9 — unmount, dismissal, deregistration, decision, or retention eviction; resolving an expired address returns the control plane's standard not-found error defined in [file 10].
3. **Persistence.** Addresses are not guaranteed stable across application restart; cross-run references require config-assigned deterministic IDs restored via snapshot (AVUI-CTL-005).
4. **Escaping and comparison.** Producers and consumers follow the one-pass codec and canonical comparison rules of AVUI-CTL-004; `.` and `..` segments are always rejected.
5. **Chain validity.** Every address matches exactly one allowed chain of Table 3.10, with no repeated class segment (AVUI-CTL-007).
6. **Scope of this chapter.** This grammar names objects only. Operations on addressed objects — inspect, list, get, watch, invoke, set, focus, select, scroll, inject-input, refresh, update-binding, export, snapshot, restore, approve, deny, lifecycle — and their envelopes are defined in [file 10] (AVUI-CTL-006) [SRC-C N-48].

Informative examples: `avui://app/ops/view/dashboard/widget/process_table`, `avui://app/ops/provider/proc_poll`, `avui://app/ops/command/table.sort`, the escaped widget address `avui://app/ops/view/main/widget/log%2Ferrors` for the widget whose ID is `log/errors`, and `avui://app/ops/tag/agent%3Aplanner` for the tag `agent:planner` (the namespace separator `:` is outside the unreserved set and encodes as `%3A`).

**Table 3.11 — Normative requirements: control-object identity**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-003 | Every instance of an addressable object class (application, session, view, overlay, widget, provider, model, binding, command, selection set, tag, snapshot, approval, diagnostic, semantic tree) MUST receive a stable scoped address conforming to Schema 3.1 and Table 3.10; addresses MUST be derived from stable IDs or registered names, never from structural paths. | Unit or property test; Protocol conformance test (control-plane addressing) | core-1.0 | [SRC-C N-47, N-48, D-28]; retained item 125; [RAT §3] |
| AVUI-CTL-004 | Address producers MUST percent-encode each path segment exactly once per Schema 3.1 (uppercase hex); consumers MUST decode exactly once, accept uppercase and lowercase percent hex, and reject malformed percent sequences, non-UTF-8 octets, and the segments `.` and `..`; consumers MUST NOT infer double encoding from `%` sequences that remain after one decode. Address equivalence MUST be decided by the canonical comparison form: decode once, then re-encode canonically with minimal encoding and uppercase hex. | Unit or property test (encode/decode round-trip and canonical-form comparison over an adversarial ID corpus) | core-1.0 | [SRC-C N-48] |
| AVUI-CTL-005 | Addresses MUST survive re-layout, reordering, and reparenting of the addressed object within a run; cross-restart stability MUST be provided only through config-assigned deterministic IDs restored via the snapshot mechanism, and documentation MUST state that addresses are otherwise run-scoped. | Unit or property test; Specification review | core-1.0 | [SRC-C N-48] |
| AVUI-CTL-006 | The `avui://` grammar in this chapter MUST define identity only; the versioned operation envelope, side-effect levels, capabilities, and result schemas MUST be defined exclusively in [file 10], and no other chapter MUST introduce a competing object-addressing scheme. | Specification review | core-1.0 | [SRC-C N-48, D-28]; [RAT §3] |
| AVUI-CTL-007 | Every address MUST match exactly one allowed chain of Table 3.10; a class segment MUST NOT appear more than once in an address, and consumers MUST reject addresses that parse under Schema 3.1 but match no allowed chain of Table 3.10. | Unit or property test (chain conformance corpus); Specification review | core-1.0 | [SRC-C N-48]; [RAT §3] |

### 3.6 View Ownership, the Overlay Stack, and Named View Modes

The application-level ownership of Views is the top of the widget tree: the Application owns the mounted View roots and the overlay stack, and each View carries its own focus history and overlay roots, so that switching Views never leaks focus or overlay state across View boundaries. A modal overlay traps focus, closes topmost-first, and z-orders by stack position; every View state transition emits its corpus `view.*` event, and switching Views produces exactly one damage event (AVUI-DOM-010). The view registry additionally supports named modes — bounded groups of Views with one default, registered declaratively or programmatically — with unknown mode names failing as typed `avui.error/v1` records and group sizes bounded with a visible overflow counter (AVUI-DOM-011). Activating a mode is specified as one transaction by [file 03, §4.3.3] (AVUI-RUN-047). (Ratified from DESIGN 15, D-34, 2026-12-14.)

**Table 3.12 — Normative requirements: view ownership, overlay stack, and named view modes**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOM-010 | The Application MUST own the mounted View roots and the overlay stack; each View MUST carry its own focus history and overlay roots. A modal overlay MUST trap focus, close topmost-first, and z-order by stack position; every View state transition MUST emit its corpus `view.*` event, and switching Views MUST produce exactly one damage event. | Specification review; Traceability-matrix audit | core-1.0 | D-34; 02/27a; t/09; RUN-027/028/043 ●, FOC-001…008 ●; `runtime/view.py`, `focus/manager.py:611-617`; ratified from DESIGN 15 (2026-12-14) |
| AVUI-DOM-011 | The view registry MUST support named modes: bounded groups of Views with one default, registered declaratively or programmatically. Unknown mode names MUST fail with a typed `avui.error/v1` record; group sizes MUST be bounded with a visible overflow counter. | API surface inspection; Specification review | core-1.0 | D-34; 02/27d; t/01, t/09; RUN-027 ●; DP-05, DP-06; ratified from DESIGN 15 (2026-12-14) |

### 3.7 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-08-25 | Initial draft of chapter 3 per outline §3 and ratifications. | AVUI-DOM-001…008, AVUI-API-001…002, AVUI-TAG-001…002, AVUI-STA-001…005, AVUI-CTL-003…006 | drafting stage / pending |
| 1.0.0-draft.0 | 2026-08-25 | Provenance-label correction: all `[SRC-A §…]`/`[SRC-B §…]` citations re-attributed to the binding convention SRC-A = Draft 0.1, SRC-B = AVUI-DESIGN-SPEC (40 citations swapped; `DS:*`/`D01:*` legacy IDs unchanged and verified correct). | (no requirement semantics changed) | independent reviewer / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Cross-reference correction: the widget lifecycle dimension/hooks owner in Table 3.7 rerouted from [file 03] to [file 05] (widget contract owner). | (no requirement semantics changed) | independent reviewer / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-08-25 | Review revision pass 1: keyword binding remediation; `avui://` grammar corrections (scoped widget example, decodable one-pass codec with canonical comparison, `.`/`..` exclusion, lowercase hex acceptance, allowed-chain Table 3.10, `session`/`binding` classes); legacy alias normalization to `DS:*`/`D01:*`; provenance column added to Table 3.1; seven new Table 3.9 address-class rows; selector-resolution folded into AVUI-DOM-007; negative/zero-size rule folded into AVUI-DOM-003; added AVUI-DOM-009, AVUI-STA-006, AVUI-CTL-007; document-control metadata completed. | AVUI-DOM-001…009, AVUI-API-001…002, AVUI-TAG-001…002, AVUI-STA-001…006, AVUI-CTL-003…007 | independent reviewer (revision pass 1) / pending Stage 4 integration review |
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: verification-method fields normalized to the [file 00, §1.3.1] registry (18 rows: case variants capitalized; shortened forms (`unit test`, `headless golden test`, `soak run`) and unregistered phrases mapped to the least-semantics-changing registered phrases; qualifiers preserved). No normative statement, applicability, or provenance changed. | AVUI-DOM-001, AVUI-DOM-002, AVUI-DOM-009, AVUI-DOM-003, AVUI-DOM-005, AVUI-API-001, AVUI-DOM-006, AVUI-DOM-008, AVUI-TAG-001, AVUI-TAG-002, AVUI-STA-003, AVUI-STA-004, AVUI-STA-005, AVUI-STA-006, AVUI-CTL-003, AVUI-CTL-004, AVUI-CTL-005, AVUI-CTL-007 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
| 1.0.0-draft.2 | 2026-12-14 | R4 wave-end ratification: ratified two DESIGN 15 rows — AVUI-DOM-010/011 — into the new §3.6 and Table 3.12 (application-owned view roots and overlay stack with per-View focus history and overlay roots, modal trapping, one damage event per View switch; named view modes with typed unknown-name failure and bounded group sizes); Version History renumbered §3.6 → §3.7; provenance qualified "D-34; …; ratified from DESIGN 15 (2026-12-14)" per AVUI-DOC-005/011. | AVUI-DOM-010, AVUI-DOM-011 | R4 wave-end batch / orchestrator |
