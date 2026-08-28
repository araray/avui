// Shared bounded predicate core — file 08 §9.2 (AVUI-TAG-007…012).
//
// One engine for tag queries, style selectors, event routing, and inspector
// filters (AVUI-TAG-011, RAT §5): the atom set of Table 9.3 (tag, prefix,
// type, ID, state, provenance) plus NOT/AND/OR/grouping with precedence
// `!` > `,` > `|` (AVUI-TAG-007), the complexity envelope of §9.2.2
// (AVUI-TAG-008), compile-once immutable matchers (AVUI-TAG-009), and the
// combined `event-pattern @ tag-query` selector (AVUI-TAG-012). Document
// order of results (AVUI-DOM-008) is the index's job, not the matcher's.
//
// The core evaluates against the abstract TaggableNode interface; the M3
// Widget will implement it.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/render/style.hpp>
#include <avui/runtime/event.hpp>
#include <avui/tags/tag.hpp>

namespace avui::tags {

// --- Complexity envelope (AVUI-TAG-008; measured against the normalized
// text per §9.2.1). Exceeding any bound is a typed compile error with a
// source location, never silent truncation.
inline constexpr std::size_t kMaxQueryLength = 512;    // normalized chars
inline constexpr std::size_t kMaxQueryAtoms = 64;      // post-desugar atoms
inline constexpr std::size_t kMaxOrAlternatives = 16;  // per OR level
inline constexpr std::size_t kMaxQueryDepth = 8;       // parenthesis depth

// Closed pseudo-state set (file 04 §5.5.1): projections of the orthogonal
// state dimensions of file 02 §3.4.1 for matching only (AVUI-STA-001).
// Unknown pseudo-state names are a compile error (AVUI-TAG-010).
inline constexpr std::string_view kPseudoStates[] = {
    "focus",   "focus-within", "disabled", "selected", "checked", "hover",
    "pressed", "loading",      "unavailable", "error", "invalid",
};
bool is_known_pseudo_state(std::string_view name) noexcept;

// Abstract tree node the predicate core and tag index operate over. The M3
// Widget implements this; tests use a mock. Identity: stable widget ID
// (AVUI-DOM-006), registered type name (file 05), tag assignments with
// provenance (AVUI-TAG-002), pseudo-state projection, and parent/child links
// from which document order derives (preorder, AVUI-DOM-008).
class TaggableNode {
public:
    virtual ~TaggableNode() = default;
    virtual std::string_view id() const = 0;
    virtual std::string_view type_name() const = 0;
    virtual const std::vector<TagAssignment>& tag_assignments() const = 0;
    // State projection: true iff the pseudo-state holds for this node.
    // `name` is always a member of the closed set (validated at compile).
    virtual bool pseudo_state(std::string_view name) const = 0;
    virtual const TaggableNode* parent() const = 0;
    virtual std::size_t child_count() const = 0;
    virtual const TaggableNode* child(std::size_t index) const = 0;

    // --- M2b style-engine extensions (AVUI-STY-003) ---
    // Both have default implementations so existing M2a implementations stay
    // valid; the M3 Widget overrides them.
    // Per-instance style patch of the fixed resolution chain (chain tier
    // "instance style"); nullptr means no instance style.
    virtual const Style* instance_style() const { return nullptr; }
    // Freshness projection feeding the `stale` state overlay (provider
    // freshness good/stale/degraded, file 06 §7.6.5 / file 05 Table 6.4);
    // a projection only — no new state storage (AVUI-STY-002).
    virtual bool stale() const { return false; }
};

// Registered widget type names (file 05 owns registration and the registered
// spellings; this is the M2a stand-in consumed by the compiler). Type
// operands match ASCII case-insensitively and are stored in the registered
// spelling when known (§9.2.1 normalization rule 4).
class TypeRegistry {
public:
    // Registers a type name; returns false unless it is uppercase-leading
    // (type-name = ALPHA-UPPER *( ALPHA / DIGIT / "-" ), §9.2.1).
    bool register_type(std::string name);
    // ASCII case-insensitive lookup; nullptr when unregistered.
    const std::string* lookup(std::string_view name) const;
    std::size_t size() const noexcept { return by_lower_.size(); }

private:
    std::map<std::string, std::string> by_lower_; // folded → registered
};

// --- Predicate AST (post-desugar: compact forms are AND compositions,
// §9.2.1 normalization rule 5) ---

enum class AtomKind : std::uint8_t {
    Tag,    // exact normalized tag
    Prefix, // namespace prefix (`agent:*`); value is the namespace
    Id,     // exact widget ID (`#refresh`); at most one match (AVUI-DOM-006)
    Type,   // registered type name, ASCII case-insensitive
    Any,    // `*` — matches every widget
    State,  // pseudo-state projection (`:disabled`)
    From,   // provenance (`from(plugin)`); `authority` is set
};

struct Atom {
    AtomKind kind = AtomKind::Any;
    std::string value;         // tag text / namespace / ID / type spelling / state
    Provenance authority = Provenance::Code; // From only
    bool type_known = false;   // Type only: registered at compile time;
                               // unknown types match nothing (AVUI-TAG-010)

    bool operator==(const Atom& o) const noexcept {
        return kind == o.kind && value == o.value &&
               authority == o.authority && type_known == o.type_known;
    }
};

struct Expr {
    enum class Kind : std::uint8_t { Atom, Not, And, Or } kind = Kind::Atom;
    Atom atom;                       // Kind::Atom only
    std::vector<Expr> children;      // Not: 1; And/Or: >= 2
    std::size_t position = 0;        // char offset in the normalized text
};

// Surface text of an atom/expression for plan diagnostics (AVUI-TAG-015):
// "tag:prod", "prefix:agent", "id:refresh", "type:Table", "any:*",
// "state:disabled", "from:plugin", "not(...)", "and(...)", "or(...)".
std::string describe(const Atom& atom);
std::string describe(const Expr& expr);

// --- Diagnostics (AVUI-TAG-007/010): selector text, char position,
// correction hint. Errors suppress the matcher; warnings do not.

enum class DiagSeverity : std::uint8_t { Error, Warning };

struct Diagnostic {
    DiagSeverity severity;
    std::string code;     // "tag.query.parse", "tag.query.length", …
    std::string text;     // the selector text diagnosed (AVUI-TAG-007)
    std::size_t position; // char offset; npos when not positional
    std::string message;
    std::string hint;     // correction hint (AVUI-TAG-007)
};
inline constexpr std::size_t kNoPosition = ~std::size_t{0};

// Immutable compiled matcher (AVUI-TAG-009): compile once, reuse; evaluation
// is a pure function of (matcher, node). Generation binding is the index's.
struct CompileResult;
class Matcher {
public:
    bool matches(const TaggableNode& node) const;
    // Deterministic positive atoms whose truth established a successful
    // match, in expression order (AVUI-TAG-018). Negated predicates are
    // omitted when a positive reason exists; a purely negative match falls
    // back to the normalized expression description so every selected
    // member remains explainable.
    std::vector<std::string> match_reasons(const TaggableNode& node) const;
    // True when matching observes a pseudo-state that may change without a
    // structural/tag index mutation (focus, visibility, enablement, etc.).
    // Live selections use this to avoid caching state-sensitive membership
    // solely by TagIndex generation.
    bool observes_runtime_state() const noexcept;
    const Expr& root() const noexcept { return root_; }
    const std::string& normalized_text() const noexcept { return normalized_; }
    std::size_t atom_count() const noexcept { return atoms_; }

private:
    friend CompileResult compile_query(std::string_view, const TypeRegistry*);
    Expr root_;
    std::string normalized_;
    std::size_t atoms_ = 0;
};

struct CompileResult {
    std::optional<Matcher> matcher; // absent iff any Error diagnostic
    std::vector<Diagnostic> diagnostics;
    std::string normalized_text;
    bool ok() const noexcept { return matcher.has_value(); }
};

// Compile a tag query per §9.2.1/§9.2.2. `types` (may be null) resolves type
// atoms; an unregistered type produces the AVUI-TAG-010 lint warning and a
// matcher that matches nothing for that atom — never a tag reinterpretation.
CompileResult compile_query(std::string_view text,
                            const TypeRegistry* types = nullptr);

// --- Combined selector (AVUI-TAG-012): `event-pattern @ tag-query`.
// The event-pattern grammar (dotted names, `*`, trailing glob `table.*`) is
// imported from file 04 §5.6.9; this module owns only the composition.

struct EventPattern {
    enum class Kind : std::uint8_t { Any, Exact, PrefixGlob } kind = Kind::Any;
    std::string value; // Exact: event type; PrefixGlob: prefix before ".*"

    bool matches(std::string_view event_type) const;
};

struct CombinedSelector {
    EventPattern event;              // Any when the pattern part is `*`
    std::optional<Matcher> query;    // absent when no `@` part
    std::string normalized_text;

    // (event, widget) pair match: pattern filters the event, query filters
    // the originating widget (§9.2.3). A present query requires a non-null
    // origin.
    bool matches(const Event& e, const TaggableNode* origin) const;

    // AVUI-TAG-012: in widget-targeting surfaces the event-pattern component
    // must be `*` or absent.
    bool widget_targeting_valid() const noexcept {
        return event.kind == EventPattern::Kind::Any;
    }
};

struct CombinedResult {
    std::optional<CombinedSelector> selector;
    std::vector<Diagnostic> diagnostics;
    bool ok() const noexcept { return selector.has_value(); }
};

// Compile a combined selector for channel subscriptions. The whole text is
// bounded by kMaxQueryLength (bounded-everything, DS:SEC-009 analogue);
// the query half additionally enforces the full §9.2.2 envelope.
CombinedResult compile_combined(std::string_view text,
                                const TypeRegistry* types = nullptr);

// Compile for a widget-targeting surface (queries, selection sets, group
// operations): the input is a tag query, optionally in the combined form
// `*@query`; any other event pattern is a diagnostic error (AVUI-TAG-012).
CompileResult compile_widget_targeting(std::string_view text,
                                       const TypeRegistry* types = nullptr);

} // namespace avui::tags
