// AVUI style selector surface — file 04 §5.5.1 (AVUI-STY-002).
//
// The bounded style selector surface: type selectors (`Button`), class
// selectors (`.metrics` — the style-surface spelling of the tag predicate on
// `metrics`, file 08 §9.2.4), ID selectors (`#id`), descendant composition
// (`Dialog Button` — the style-only combinator, tests ancestry), and the 11
// pseudo-states of file 04 §5.5.1. Every compound compiles to the shared
// bounded predicate core of file 08 (tags::compile_query); the descendant
// combinator is layered on top here.
//
// Anything beyond the bounded surface is a parse error, never a
// reinterpretation: sibling/child combinators (`A + B`, `A ~ B`, `A > B`),
// attribute selectors (`[x]`), the universal selector (`*`), OR/NOT/grouping
// (`|`, `!`, parens), namespace prefixes (`ns:*`), `from(...)`, the explicit
// `type:Name` form, and event patterns (`@`). There is no specificity
// computation anywhere (AVUI-STY-003: declaration order only).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/tags/predicate.hpp>

namespace avui::style {

// Surface bounds (bounded-everything analogue of AVUI-TAG-008): the whole
// selector is bounded by the shared query length bound, and the descendant
// chain is bounded by the query depth bound.
inline constexpr std::size_t kMaxSelectorLength = tags::kMaxQueryLength; // 512
inline constexpr std::size_t kMaxSelectorCompounds = tags::kMaxQueryDepth; // 8

struct SelectorResult;
SelectorResult compile_selector(std::string_view text,
                                const tags::TypeRegistry* types = nullptr);

// Immutable compiled style selector: a descendant chain of compounds, each a
// compiled core matcher in ancestor-to-descendant order. Compile once,
// reuse; matching is a pure function of (selector, node) (AVUI-TAG-009).
class StyleSelector {
public:
    // Descendant matching: the node must match the last compound, and each
    // preceding compound must match some ancestor, innermost-first (greedy
    // ancestor walk — correct for the descendant combinator).
    bool matches(const tags::TaggableNode& node) const;

    const std::string& normalized_text() const noexcept { return normalized_; }
    std::size_t compound_count() const noexcept { return compounds_.size(); }

private:
    friend struct SelectorResult;
    friend SelectorResult compile_selector(std::string_view,
                                           const tags::TypeRegistry*);
    std::vector<tags::Matcher> compounds_; // ancestor -> descendant
    std::string normalized_;
};

struct SelectorResult {
    std::optional<StyleSelector> selector; // absent iff any Error diagnostic
    std::vector<tags::Diagnostic> diagnostics;
    std::string normalized_text;
    bool ok() const noexcept { return selector.has_value(); }
};

// Compile a style selector per file 04 §5.5.1. `types` (may be null)
// resolves type names as in the predicate core: unknown types are lint
// warnings and match nothing until registration + recompile (AVUI-TAG-010).
SelectorResult compile_selector(std::string_view text,
                                const tags::TypeRegistry* types);

} // namespace avui::style
