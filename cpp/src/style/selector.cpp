// Style selector surface implementation — file 04 §5.5.1 (AVUI-STY-002).
// Surface parsing happens here; every compound is compiled through the
// shared bounded predicate core (tags::compile_query, file 08 §9.2), so
// pseudo-state validation, normalization, and the complexity envelope are
// enforced by one engine (RAT §5).
//
// Interpretation decisions (recorded in AGENTS_CONTEXT.md):
// - Class and ID suffixes scan ident characters [A-Za-z0-9-_] only; tags
//   with namespaces or dots are not addressable through the class-selector
//   spelling (the tag query surface covers those).
// - The explicit `type:Name` form is a query-surface spelling and is
//   rejected here; the style surface spells types bare (`Button`).
// - Diagnostic positions are byte offsets into the trimmed selector text;
//   core diagnostics are rebased onto the whole selector.
#include <avui/style/selector.hpp>

#include <avui/text/utf8.hpp>

namespace avui::style {

namespace {

constexpr std::string_view kSurfaceHint =
    "the style selector surface (AVUI-STY-002) is Type, .class, #id, "
    ":pseudo-state, and descendant composition by whitespace, e.g. "
    "'Dialog Button.metrics:disabled'";

bool is_ident_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '-' || c == '_';
}

bool is_type_name_char(char c) noexcept { return is_ident_char(c); }

struct SurfaceCompiler {
    std::string original; // as passed (diagnostics)
    std::string text;     // trimmed
    const tags::TypeRegistry* types = nullptr;
    std::vector<tags::Diagnostic> diags;
    bool failed = false;

    void error(std::string code, std::size_t position, std::string message,
               std::string hint = std::string(kSurfaceHint)) {
        failed = true;
        diags.push_back(tags::Diagnostic{tags::DiagSeverity::Error,
                                         std::move(code), original, position,
                                         std::move(message), std::move(hint)});
    }

    // Parse one compound into predicate-core query text (AND-joined atoms).
    // Returns false on a surface error (reported).
    bool parse_compound(std::size_t begin, std::size_t end,
                        std::string& core_text) {
        std::vector<std::string> pieces;
        std::size_t i = begin;
        const char c0 = text[i];
        if (c0 >= 'A' && c0 <= 'Z') {
            const std::size_t s = i;
            while (i < end && is_type_name_char(text[i]))
                ++i;
            pieces.push_back(text.substr(s, i - s)); // type, author spelling
        } else if (c0 != '.' && c0 != '#' && c0 != ':') {
            error("style.selector.surface", i,
                  std::string("a compound must begin with a Type, '.', '#', "
                              "or ':' — got '") +
                      c0 + "'");
            return false;
        }
        while (i < end) {
            const char c = text[i];
            const char* label = nullptr;
            if (c == '#')
                label = "a widget ID";
            else if (c == '.')
                label = "a class name";
            else if (c == ':')
                label = "a pseudo-state";
            else {
                error("style.selector.surface", i,
                      std::string("character '") + c +
                          "' is outside the bounded style selector surface");
                return false;
            }
            ++i;
            const std::size_t s = i;
            while (i < end && is_ident_char(text[i]))
                ++i;
            if (i == s) {
                error("style.selector.parse", s,
                      std::string("expected ") + label + " after '" + c + "'");
                return false;
            }
            std::string piece = text.substr(s, i - s);
            if (c == '#')
                piece.insert(0, "#");
            else if (c == ':')
                piece.insert(0, ":");
            // class: bare tag text; the core folds and validates it
            pieces.push_back(std::move(piece));
        }
        if (pieces.empty()) {
            error("style.selector.parse", begin, "empty compound");
            return false;
        }
        core_text.clear();
        for (std::size_t k = 0; k < pieces.size(); ++k) {
            if (k)
                core_text += ',';
            core_text += pieces[k];
        }
        return true;
    }
};

} // namespace

bool StyleSelector::matches(const tags::TaggableNode& node) const {
    if (compounds_.empty() || !compounds_.back().matches(node))
        return false;
    const tags::TaggableNode* anchor = &node;
    for (std::size_t i = compounds_.size() - 1; i-- > 0;) {
        // Greedy innermost-first ancestor walk (descendant combinator).
        const tags::TaggableNode* p = anchor->parent();
        bool found = false;
        while (p) {
            if (compounds_[i].matches(*p)) {
                anchor = p;
                found = true;
                break;
            }
            p = p->parent();
        }
        if (!found)
            return false;
    }
    return true;
}

SelectorResult compile_selector(std::string_view text,
                                const tags::TypeRegistry* types) {
    SurfaceCompiler c;
    c.original = std::string(text);
    c.types = types;

    // Normalization mirrors file 08 §9.2.1: trim; single line; UTF-8; the
    // shared length bound (NFC is identity over the ASCII surface grammar).
    std::string_view sv = text;
    auto is_ws = [](char ch) {
        return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' ||
               ch == '\v' || ch == '\f';
    };
    while (!sv.empty() && is_ws(sv.front()))
        sv.remove_prefix(1);
    while (!sv.empty() && is_ws(sv.back()))
        sv.remove_suffix(1);
    c.text = std::string(sv);

    SelectorResult out;
    if (c.text.empty()) {
        c.error("style.selector.parse", 0, "selector is empty");
        out.diagnostics = std::move(c.diags);
        return out;
    }
    if (const std::size_t nl = c.text.find_first_of("\r\n");
        nl != std::string::npos) {
        c.error("style.selector.crlf", nl,
                "selector contains a line break; a selector is a single line");
        out.diagnostics = std::move(c.diags);
        out.normalized_text = c.text;
        return out;
    }
    if (!text::is_valid_utf8(c.text)) {
        c.error("style.selector.parse", 0,
                "selector is not well-formed UTF-8");
        out.diagnostics = std::move(c.diags);
        out.normalized_text = c.text;
        return out;
    }
    if (c.text.size() > kMaxSelectorLength) {
        c.error("style.selector.length", kMaxSelectorLength,
                "selector exceeds the 512-character bound (AVUI-TAG-008 "
                "analogue)");
        out.diagnostics = std::move(c.diags);
        out.normalized_text = c.text;
        return out;
    }

    // Split into compounds on whitespace runs (the descendant combinator).
    std::vector<std::pair<std::size_t, std::size_t>> spans; // [begin, end)
    std::size_t i = 0;
    while (i < c.text.size()) {
        while (i < c.text.size() && (c.text[i] == ' ' || c.text[i] == '\t'))
            ++i;
        if (i >= c.text.size())
            break;
        const std::size_t s = i;
        while (i < c.text.size() && c.text[i] != ' ' && c.text[i] != '\t')
            ++i;
        spans.emplace_back(s, i);
    }
    if (spans.size() > kMaxSelectorCompounds) {
        c.error("style.selector.depth", spans[kMaxSelectorCompounds].first,
                "descendant chain has more than 8 compounds "
                "(AVUI-TAG-008 depth bound analogue)",
                "flatten the selector; descendant chains are bounded at 8");
    }

    StyleSelector sel;
    std::string normalized;
    for (const auto& [begin, end] : spans) {
        std::string core_text;
        if (!c.parse_compound(begin, end, core_text))
            continue;
        tags::CompileResult core = tags::compile_query(core_text, c.types);
        // Rebase core diagnostics onto the whole selector text.
        for (tags::Diagnostic d : core.diagnostics) {
            d.text = c.original;
            if (d.position != tags::kNoPosition)
                d.position += begin;
            if (d.severity == tags::DiagSeverity::Error)
                c.failed = true;
            c.diags.push_back(std::move(d));
        }
        if (core.ok()) {
            sel.compounds_.push_back(std::move(*core.matcher));
            if (!normalized.empty())
                normalized += ' ';
            normalized += core.normalized_text;
        }
    }
    sel.normalized_ = normalized;
    out.normalized_text = normalized;
    out.diagnostics = std::move(c.diags);
    if (!c.failed && !sel.compounds_.empty())
        out.selector = std::move(sel);
    return out;
}

} // namespace avui::style
