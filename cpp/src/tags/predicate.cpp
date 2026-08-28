// Shared bounded predicate core implementation — file 08 §9.2
// (AVUI-TAG-007…012). Grammar per the declared ABNF of §9.2.1 (quoted
// literals matched case-sensitively); whole-query normalization per the
// "Query normalization" paragraph; complexity envelope of §9.2.2 enforced at
// compile time with typed errors, never silent truncation (AVUI-TAG-008).
//
// Interpretation decisions (recorded in AGENTS_CONTEXT.md):
// - NFC for queries is identity over the ASCII-accepted grammar, as for
//   tags (see tags/tag.hpp).
// - Complexity bounds count atoms AFTER compact-form desugaring
//   (`Table.metrics` is 2 atoms) — the conservative reading of §9.2.2.
// - Diagnostic positions are byte offsets into the normalized text, equal to
//   character positions for ASCII selector text.
// - from(auth) is node-local: at least one tag assignment on the widget
//   carries the named provenance (the composable reading of Table 9.3).

#include <avui/tags/predicate.hpp>

#include <algorithm>
#include <utility>

#include <avui/text/utf8.hpp>

namespace avui::tags {

bool is_known_pseudo_state(std::string_view name) noexcept {
    for (std::string_view s : kPseudoStates)
        if (s == name)
            return true;
    return false;
}

namespace {

std::string fold_ascii(std::string_view s) {
    std::string out(s);
    for (char& c : out)
        if (c >= 'A' && c <= 'Z')
            c = static_cast<char>(c - 'A' + 'a');
    return out;
}

bool is_ident_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '-' || c == '_';
}

// Run characters that may appear inside a generic atom (superset of every
// atom form's charset; classification validates the exact form).
bool is_atom_char(char c) noexcept {
    return is_ident_char(c) || c == '.' || c == ':' || c == '*';
}

bool is_type_name_char(char c) noexcept {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '-';
}

std::size_t count_chars(std::string_view s) {
    // Precondition: s is valid UTF-8 (checked by the caller).
    std::size_t n = 0, i = 0;
    while (i < s.size()) {
        const auto r = text::decode_one(s, i);
        i += r.length > 0 ? r.length : 1;
        ++n;
    }
    return n;
}

} // namespace

// --- TypeRegistry ---

bool TypeRegistry::register_type(std::string name) {
    if (name.empty() || name[0] < 'A' || name[0] > 'Z')
        return false;
    for (char c : name)
        if (!is_type_name_char(c))
            return false;
    by_lower_[fold_ascii(name)] = std::move(name);
    return true;
}

const std::string* TypeRegistry::lookup(std::string_view name) const {
    const auto it = by_lower_.find(fold_ascii(name));
    return it == by_lower_.end() ? nullptr : &it->second;
}

// --- describe (AVUI-TAG-015 plan diagnostics) ---

std::string describe(const Atom& atom) {
    switch (atom.kind) {
    case AtomKind::Tag:    return "tag:" + atom.value;
    case AtomKind::Prefix: return "prefix:" + atom.value;
    case AtomKind::Id:     return "id:" + atom.value;
    case AtomKind::Type:   return "type:" + atom.value;
    case AtomKind::Any:    return "any:*";
    case AtomKind::State:  return "state:" + atom.value;
    case AtomKind::From:
        return std::string("from:") + to_string(atom.authority);
    }
    return "?";
}

std::string describe(const Expr& expr) {
    switch (expr.kind) {
    case Expr::Kind::Atom: return describe(expr.atom);
    case Expr::Kind::Not:  return "not(" + describe(expr.children[0]) + ")";
    case Expr::Kind::And:
    case Expr::Kind::Or: {
        std::string out = expr.kind == Expr::Kind::And ? "and(" : "or(";
        for (std::size_t i = 0; i < expr.children.size(); ++i) {
            if (i) out += ',';
            out += describe(expr.children[i]);
        }
        return out + ')';
    }
    }
    return "?";
}

// --- evaluation (pure function of matcher and node, AVUI-TAG-009) ---

namespace {

bool eval_atom(const Atom& a, const TaggableNode& n) {
    switch (a.kind) {
    case AtomKind::Tag:
        for (const TagAssignment& as : n.tag_assignments())
            if (as.tag.text() == a.value)
                return true;
        return false;
    case AtomKind::Prefix:
        for (const TagAssignment& as : n.tag_assignments())
            if (as.tag.in_namespace(a.value))
                return true;
        return false;
    case AtomKind::Id:
        return n.id() == a.value;
    case AtomKind::Type:
        // Unregistered types match nothing until registration + recompile
        // (AVUI-TAG-010); known types are stored in the registered spelling.
        return a.type_known && n.type_name() == a.value;
    case AtomKind::Any:
        return true;
    case AtomKind::State:
        return n.pseudo_state(a.value);
    case AtomKind::From:
        for (const TagAssignment& as : n.tag_assignments())
            if (as.provenance == a.authority)
                return true;
        return false;
    }
    return false;
}

bool eval(const Expr& e, const TaggableNode& n) {
    switch (e.kind) {
    case Expr::Kind::Atom: return eval_atom(e.atom, n);
    case Expr::Kind::Not:  return !eval(e.children[0], n);
    case Expr::Kind::And:
        return std::all_of(e.children.begin(), e.children.end(),
                           [&](const Expr& c) { return eval(c, n); });
    case Expr::Kind::Or:
        return std::any_of(e.children.begin(), e.children.end(),
                           [&](const Expr& c) { return eval(c, n); });
    }
    return false;
}

void collect_positive_reasons(const Expr& e, const TaggableNode& n,
                              std::vector<std::string>& out) {
    switch (e.kind) {
    case Expr::Kind::Atom:
        if (eval_atom(e.atom, n))
            out.push_back(describe(e.atom));
        return;
    case Expr::Kind::Not:
        // A negative predicate is a filter, not a positive membership
        // reason. Purely negative queries receive the whole expression as a
        // fallback below so their members remain explainable.
        return;
    case Expr::Kind::And:
        for (const Expr& child : e.children)
            collect_positive_reasons(child, n, out);
        return;
    case Expr::Kind::Or:
        for (const Expr& child : e.children) {
            if (eval(child, n))
                collect_positive_reasons(child, n, out);
        }
        return;
    }
}

bool expr_observes_runtime_state(const Expr& e) noexcept {
    if (e.kind == Expr::Kind::Atom)
        return e.atom.kind == AtomKind::State;
    if (e.kind == Expr::Kind::Not)
        return expr_observes_runtime_state(e.children.front());
    return std::any_of(e.children.begin(), e.children.end(),
                       [](const Expr& child) {
                           return expr_observes_runtime_state(child);
                       });
}

} // namespace

bool Matcher::matches(const TaggableNode& node) const { return eval(root_, node); }

std::vector<std::string>
Matcher::match_reasons(const TaggableNode& node) const {
    std::vector<std::string> reasons;
    if (!matches(node))
        return reasons;
    collect_positive_reasons(root_, node, reasons);
    std::vector<std::string> unique;
    unique.reserve(reasons.size());
    for (std::string& reason : reasons) {
        if (std::find(unique.begin(), unique.end(), reason) == unique.end())
            unique.push_back(std::move(reason));
    }
    if (unique.empty())
        unique.push_back(describe(root_));
    return unique;
}

bool Matcher::observes_runtime_state() const noexcept {
    return expr_observes_runtime_state(root_);
}

// --- the compiler ---

struct QueryCompiler {
    std::string original;          // selector text as passed (diagnostics)
    std::string text;              // normalized (trimmed) text
    const TypeRegistry* types = nullptr;
    std::vector<Diagnostic> diags;
    std::size_t pos = 0;
    std::size_t depth = 0;
    std::size_t atoms = 0;
    bool failed = false;
    bool counted_out = false; // emit the atoms-bound error once

    void error(std::string code, std::size_t position, std::string message,
               std::string hint) {
        failed = true;
        diags.push_back(Diagnostic{DiagSeverity::Error, std::move(code),
                                   original, position, std::move(message),
                                   std::move(hint)});
    }
    void warn(std::string code, std::size_t position, std::string message,
              std::string hint) {
        diags.push_back(Diagnostic{DiagSeverity::Warning, std::move(code),
                                   original, position, std::move(message),
                                   std::move(hint)});
    }

    char peek() const { return pos < text.size() ? text[pos] : '\0'; }
    bool at_end() const { return pos >= text.size(); }
    void skip_ws() {
        while (pos < text.size() && (text[pos] == ' ' || text[pos] == '\t'))
            ++pos;
    }

    Expr make_atom_expr(Atom a, std::size_t start) {
        ++atoms;
        if (atoms > kMaxQueryAtoms && !counted_out) {
            counted_out = true;
            error("tag.query.atoms", start,
                  "query has more than 64 atoms (AVUI-TAG-008)",
                  "simplify the query or split it into several queries");
        }
        Expr e;
        e.kind = Expr::Kind::Atom;
        e.atom = std::move(a);
        e.position = start;
        return e;
    }

    Expr parse_query() { return parse_or(); }

    Expr parse_or() {
        Expr first = parse_and();
        std::vector<Expr> alts;
        const std::size_t pos0 = first.position;
        alts.push_back(std::move(first));
        skip_ws();
        bool fanout_reported = false;
        while (peek() == '|') {
            const std::size_t bar = pos++;
            if (alts.size() >= kMaxOrAlternatives && !fanout_reported) {
                fanout_reported = true;
                error("tag.query.or_fanout", bar,
                      "more than 16 OR alternatives at one level "
                      "(AVUI-TAG-008)",
                      "group alternatives with parentheses or split the "
                      "query");
            }
            skip_ws();
            alts.push_back(parse_and());
            skip_ws();
        }
        if (alts.size() == 1)
            return std::move(alts[0]);
        Expr e;
        e.kind = Expr::Kind::Or;
        e.children = std::move(alts);
        e.position = pos0;
        return e;
    }

    Expr parse_and() {
        Expr first = parse_unary();
        std::vector<Expr> terms;
        const std::size_t pos0 = first.position;
        terms.push_back(std::move(first));
        skip_ws();
        while (peek() == ',') {
            ++pos;
            skip_ws();
            terms.push_back(parse_unary());
            skip_ws();
        }
        if (terms.size() == 1)
            return std::move(terms[0]);
        Expr e;
        e.kind = Expr::Kind::And;
        e.children = std::move(terms);
        e.position = pos0;
        return e;
    }

    Expr parse_unary() {
        skip_ws();
        if (peek() == '!') {
            const std::size_t bang = pos++;
            Expr operand = parse_unary(); // "!" s unary — right-recursive
            Expr e;
            e.kind = Expr::Kind::Not;
            e.children.push_back(std::move(operand));
            e.position = bang;
            return e;
        }
        return parse_primary();
    }

    Expr parse_primary() {
        if (peek() == '(') {
            const std::size_t open = pos++;
            if (depth >= kMaxQueryDepth) {
                error("tag.query.depth", open,
                      "parenthesis nesting deeper than 8 (AVUI-TAG-008)",
                      "flatten the expression; at most 8 levels are allowed");
            }
            ++depth;
            skip_ws();
            Expr e = parse_query();
            skip_ws();
            if (peek() != ')')
                error("tag.query.parse", pos,
                      "expected ')' to close the group opened here",
                      "every '(' must be closed; operators inside a group "
                      "still bind ! > , > |");
            else
                ++pos;
            --depth;
            return e; // grouping is transparent in the AST (§9.2.1)
        }
        return parse_atom();
    }

    // Scan an ident = 1*( ALPHA / DIGIT / "-" / "_" ).
    std::string scan_ident() {
        const std::size_t start = pos;
        while (!at_end() && is_ident_char(text[pos]))
            ++pos;
        return text.substr(start, pos - start);
    }

    Expr parse_atom() {
        const std::size_t start = pos;
        const char c = peek();

        if (c == '#') { // id-pred = "#" ident
            ++pos;
            std::string id = scan_ident();
            if (id.empty())
                error("tag.query.parse", start,
                      "expected a widget ID after '#'",
                      "write #id, e.g. #refresh; IDs are case-sensitive");
            return make_atom_expr(Atom{AtomKind::Id, std::move(id)}, start);
        }

        if (c == ':') { // state-pred = ":" pseudo-state
            ++pos;
            std::string state = fold_ascii(scan_ident());
            if (state.empty())
                error("tag.query.parse", start,
                      "expected a pseudo-state name after ':'",
                      "write :state, e.g. :disabled");
            else if (!is_known_pseudo_state(state))
                error("tag.query.unknown_state", start,
                      "unknown pseudo-state ':" + state +
                          "' (the pseudo-state set is closed, AVUI-TAG-010)",
                      "known pseudo-states: :focus :focus-within :disabled "
                      ":selected :checked :hover :pressed :loading "
                      ":unavailable :error :invalid");
            return make_atom_expr(Atom{AtomKind::State, std::move(state)},
                                  start);
        }

        if (c == '*') { // any-type = "*"
            ++pos;
            if (!at_end() && is_atom_char(peek()))
                error("tag.query.parse", start,
                      "'*' matches every widget only as a lone atom",
                      "for a namespace prefix write ns:*, e.g. agent:*");
            return make_atom_expr(Atom{AtomKind::Any, {}}, start);
        }

        if (text.compare(pos, 5, "from(") == 0) { // from-pred, case-sensitive
            pos += 5;
            skip_ws();
            const std::size_t auth_pos = pos;
            const std::string auth = scan_ident();
            skip_ws();
            if (peek() != ')')
                error("tag.query.parse", pos, "expected ')' after from(...)",
                      "write from(config), from(code), from(theme), or "
                      "from(plugin)");
            else
                ++pos;
            Provenance p{};
            if (!provenance_from_string(auth, p))
                error("tag.query.bad_authority", auth_pos,
                      "unknown provenance authority '" + auth +
                          "' (AVUI-TAG-010)",
                      "the closed set is config, code, theme, plugin");
            Atom a;
            a.kind = AtomKind::From;
            a.authority = p;
            return make_atom_expr(std::move(a), start);
        }

        // explicit-type = "type:" type-name — only when the name is
        // uppercase-leading; "type:" + lowercase is an ordinary tag (§9.2.1).
        if (text.compare(pos, 5, "type:") == 0 && pos + 5 < text.size() &&
            text[pos + 5] >= 'A' && text[pos + 5] <= 'Z') {
            pos += 5;
            const std::size_t name_start = pos;
            while (!at_end() && is_type_name_char(text[pos]))
                ++pos;
            std::string name = text.substr(name_start, pos - name_start);
            if (!at_end() && (peek() == '.' || peek() == ':'))
                error("tag.query.parse", pos,
                      "explicit type:typeName admits no suffixes",
                      "use the compact form instead, e.g. " + name +
                          ".metrics or " + name + ":disabled");
            return make_atom_expr(make_type_atom(name, start), start);
        }

        // Generic atom run; classification is deterministic from the first
        // character (§9.2.1 atom disambiguation).
        const std::size_t run_start = pos;
        while (!at_end() && is_atom_char(text[pos]))
            ++pos;
        const std::string run = text.substr(run_start, pos - run_start);
        if (run.empty()) {
            error("tag.query.parse", start,
                  std::string("unexpected character '") + c + "'",
                  "atoms are #id, :state, *, from(...), type:Name, "
                  "TypeName, ns:*, or a tag; combine with ! , | ( )");
            return make_atom_expr(Atom{AtomKind::Any, {}}, start); // placeholder
        }
        if (run[0] >= 'A' && run[0] <= 'Z')
            return parse_compact_type(run, start);
        return parse_tag_or_prefix(run, start);
    }

    Atom make_type_atom(const std::string& name, std::size_t start) {
        Atom a;
        a.kind = AtomKind::Type;
        const std::string* registered = types ? types->lookup(name) : nullptr;
        if (registered) {
            a.value = *registered; // registered spelling (§9.2.1 rule 4)
            a.type_known = true;
        } else {
            a.value = name; // author spelling; matches nothing (AVUI-TAG-010)
            a.type_known = false;
            warn("tag.query.unknown_type", start,
                 "unknown widget type '" + name +
                     "' (lint: plugins may register it later)",
                 "the matcher matches nothing for this atom until the type "
                 "is registered and the query recompiled");
        }
        return a;
    }

    // compact-type = type-name *( "." tag-ref / ":" pseudo-state ) —
    // surface sugar for AND composition (§9.2.1).
    Expr parse_compact_type(const std::string& run, std::size_t start) {
        std::size_t i = 0;
        while (i < run.size() && is_type_name_char(run[i]))
            ++i;
        Atom type_atom = make_type_atom(run.substr(0, i), start);

        std::vector<Expr> terms;
        terms.push_back(make_atom_expr(std::move(type_atom), start));
        while (i < run.size()) {
            if (run[i] == '.') {
                ++i;
                const std::size_t s = i;
                while (i < run.size() && is_ident_char(run[i]))
                    ++i;
                const std::string ref = run.substr(s, i - s); // no dots
                if (ref.empty()) {
                    error("tag.query.parse", start + s,
                          "expected a tag suffix after '.'",
                          "compact suffixes are .tag or :state, e.g. "
                          "Table.metrics");
                    break;
                }
                try {
                    Tag t = Tag::parse(ref); // folds + validates
                    terms.push_back(make_atom_expr(
                        Atom{AtomKind::Tag, t.text()}, start + s));
                } catch (const TagError& e) {
                    error("tag.query.parse", start + s, e.what(),
                          "compact tag suffixes are single dot-free "
                          "segments of at most 32 chars");
                    break;
                }
            } else if (run[i] == ':') {
                ++i;
                const std::size_t s = i;
                while (i < run.size() && is_ident_char(run[i]))
                    ++i;
                const std::string state = fold_ascii(run.substr(s, i - s));
                if (state.empty()) {
                    error("tag.query.parse", start + s,
                          "expected a pseudo-state suffix after ':'",
                          "write e.g. Button:disabled");
                    break;
                }
                if (!is_known_pseudo_state(state))
                    error("tag.query.unknown_state", start + s,
                          "unknown pseudo-state ':" + state +
                              "' (the pseudo-state set is closed, "
                              "AVUI-TAG-010)",
                          "known pseudo-states: :focus :focus-within "
                          ":disabled :selected :checked :hover :pressed "
                          ":loading :unavailable :error :invalid");
                terms.push_back(
                    make_atom_expr(Atom{AtomKind::State, state}, start + s));
            } else {
                error("tag.query.parse", start + i,
                      std::string("unexpected character '") + run[i] +
                          "' in compact type selector",
                      "compact suffixes are .tag or :state, e.g. "
                      "Table.metrics, Button:disabled");
                break;
            }
        }
        if (terms.size() == 1)
            return std::move(terms[0]);
        Expr e;
        e.kind = Expr::Kind::And;
        e.children = std::move(terms);
        e.position = start;
        return e;
    }

    Expr parse_tag_or_prefix(const std::string& run, std::size_t start) {
        // prefix = segment ":" "*" — longest match (§9.2.1).
        if (run.size() >= 2 && run.compare(run.size() - 2, 2, ":*") == 0) {
            const std::string ns = fold_ascii(run.substr(0, run.size() - 2));
            if (ns.empty() || ns.size() > kMaxSegmentLength ||
                ns.find(':') != std::string::npos ||
                !std::all_of(ns.begin(), ns.end(), [](char ch) {
                    return is_ident_char(ch) || ch == '.';
                })) {
                error("tag.query.parse", start,
                      "invalid namespace prefix '" + run + "'",
                      "prefix queries look like agent:* — one namespace "
                      "segment of at most 32 chars");
            } else {
                return make_atom_expr(Atom{AtomKind::Prefix, ns}, start);
            }
            return make_atom_expr(Atom{AtomKind::Any, {}}, start);
        }
        try {
            Tag t = Tag::parse(run);
            return make_atom_expr(Atom{AtomKind::Tag, t.text()}, start);
        } catch (const TagError& e) {
            error("tag.query.parse", start, e.what(),
                  "tags are segment[:segment] over A-Z a-z 0-9 - _ . with "
                  "at most 64 normalized chars");
            return make_atom_expr(Atom{AtomKind::Any, {}}, start);
        }
    }
};

namespace {

// Provably-empty lint (AVUI-TAG-010 SHOULD): !*, AND of an atom with its
// own negation, an unknown type (already diagnosed), and compositions
// thereof.
bool provably_empty(const Expr& e) {
    switch (e.kind) {
    case Expr::Kind::Atom:
        return e.atom.kind == AtomKind::Type && !e.atom.type_known;
    case Expr::Kind::Not:
        return e.children[0].kind == Expr::Kind::Atom &&
               e.children[0].atom.kind == AtomKind::Any;
    case Expr::Kind::And: {
        for (const Expr& c : e.children)
            if (provably_empty(c))
                return true;
        for (const Expr& c : e.children) {
            if (c.kind != Expr::Kind::Atom)
                continue;
            for (const Expr& d : e.children)
                if (d.kind == Expr::Kind::Not &&
                    d.children[0].kind == Expr::Kind::Atom &&
                    d.children[0].atom == c.atom)
                    return true;
        }
        return false;
    }
    case Expr::Kind::Or:
        return std::all_of(e.children.begin(), e.children.end(),
                           [](const Expr& c) { return provably_empty(c); });
    }
    return false;
}

} // namespace

CompileResult compile_query(std::string_view text, const TypeRegistry* types) {
    QueryCompiler c;
    c.original = std::string(text);
    c.types = types;

    // §9.2.1 normalization: (1) trim; reject interior CR/LF — a query is a
    // single line. (2) NFC — identity over the ASCII-accepted grammar (see
    // tags/tag.hpp). (3) insignificant whitespace is handled by the parser.
    std::string_view sv = text;
    auto is_ws = [](char ch) {
        return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' ||
               ch == '\v' || ch == '\f';
    };
    while (!sv.empty() && is_ws(sv.front())) sv.remove_prefix(1);
    while (!sv.empty() && is_ws(sv.back())) sv.remove_suffix(1);
    c.text = std::string(sv);

    if (c.text.empty()) {
        c.error("tag.query.parse", 0, "query is empty",
                "write a tag, #id, :state, type, or * query");
        return CompileResult{std::nullopt, std::move(c.diags), {}};
    }
    if (const std::size_t nl = c.text.find_first_of("\r\n");
        nl != std::string::npos) {
        c.error("tag.query.crlf", nl,
                "query contains a line break; a query is a single line",
                "remove the CR/LF — use ',' or '|' to combine terms");
        return CompileResult{std::nullopt, std::move(c.diags), c.text};
    }
    if (!text::is_valid_utf8(c.text)) {
        c.error("tag.query.parse", 0, "query is not well-formed UTF-8",
                "selector text must be valid UTF-8");
        return CompileResult{std::nullopt, std::move(c.diags), c.text};
    }
    if (const std::size_t chars = count_chars(c.text);
        chars > kMaxQueryLength) {
        c.error("tag.query.length", kMaxQueryLength,
                "normalized query is " + std::to_string(chars) +
                    " characters; the bound is 512 (AVUI-TAG-008)",
                "simplify the query or split it into several queries");
        return CompileResult{std::nullopt, std::move(c.diags), c.text};
    }

    Expr root = c.parse_query();
    c.skip_ws();
    if (!c.at_end())
        c.error("tag.query.parse", c.pos,
                std::string("unexpected character '") + c.peek() + "'",
                "combine atoms with ',' (AND) or '|' (OR); '@' belongs to "
                "combined selectors (compile_combined)");

    if (c.failed)
        return CompileResult{std::nullopt, std::move(c.diags), c.text};

    if (provably_empty(root))
        c.warn("tag.query.empty_match", kNoPosition,
               "query matches no widget by construction",
               "check for contradictory terms (e.g. !* or a,!a)");

    Matcher m;
    m.root_ = std::move(root);
    m.normalized_ = c.text;
    m.atoms_ = c.atoms;
    return CompileResult{std::move(m), std::move(c.diags), c.text};
}

// --- combined selector (AVUI-TAG-012) ---

bool EventPattern::matches(std::string_view event_type) const {
    switch (kind) {
    case Kind::Any:   return true;
    case Kind::Exact: return event_type == value;
    case Kind::PrefixGlob:
        return event_type.size() > value.size() &&
               event_type.compare(0, value.size(), value) == 0 &&
               event_type[value.size()] == '.';
    }
    return false;
}

bool CombinedSelector::matches(const Event& e,
                               const TaggableNode* origin) const {
    if (!event.matches(e.type))
        return false;
    if (!query)
        return true;
    return origin != nullptr && query->matches(*origin);
}

namespace {

bool valid_dotted_name(std::string_view s) {
    if (s.empty())
        return false;
    std::size_t seg_start = 0;
    for (std::size_t i = 0; i <= s.size(); ++i) {
        if (i == s.size() || s[i] == '.') {
            if (i == seg_start)
                return false; // empty segment
            seg_start = i + 1;
        } else if (!is_ident_char(s[i])) {
            return false;
        }
    }
    return true;
}

std::optional<EventPattern> parse_event_pattern(const std::string& pat,
                                                const std::string& original,
                                                std::vector<Diagnostic>& diags,
                                                std::size_t base_pos) {
    if (pat == "*")
        return EventPattern{EventPattern::Kind::Any, {}};
    std::string p = pat;
    bool glob = false;
    if (p.size() >= 2 && p.compare(p.size() - 2, 2, ".*") == 0) {
        glob = true;
        p.erase(p.size() - 2);
    }
    if (!valid_dotted_name(p)) {
        diags.push_back(Diagnostic{
            DiagSeverity::Error, "tag.query.event_pattern", original,
            base_pos,
            "invalid event pattern '" + pat + "'",
            "event patterns are dotted names from the Table 5.9 taxonomy, "
            "the wildcard '*', or a trailing glob like 'table.*'"});
        return std::nullopt;
    }
    return EventPattern{glob ? EventPattern::Kind::PrefixGlob
                             : EventPattern::Kind::Exact,
                        std::move(p)};
}

} // namespace

CombinedResult compile_combined(std::string_view text,
                                const TypeRegistry* types) {
    const std::string original(text);
    std::vector<Diagnostic> diags;

    // Trim the whole selector; the '@' split happens on the trimmed text.
    std::string_view sv = text;
    auto is_ws = [](char ch) { return ch == ' ' || ch == '\t'; };
    while (!sv.empty() && is_ws(sv.front())) sv.remove_prefix(1);
    while (!sv.empty() && is_ws(sv.back())) sv.remove_suffix(1);
    const std::string trimmed(sv);

    if (trimmed.empty()) {
        diags.push_back(Diagnostic{DiagSeverity::Error, "tag.query.parse",
                                   original, 0, "combined selector is empty",
                                   "write event-pattern or event-pattern@query"});
        return CombinedResult{std::nullopt, std::move(diags)};
    }
    if (text::is_valid_utf8(trimmed) && count_chars(trimmed) > kMaxQueryLength) {
        diags.push_back(Diagnostic{
            DiagSeverity::Error, "tag.query.length", original, kMaxQueryLength,
            "combined selector exceeds the 512-character bound "
            "(bounded-everything analogue of AVUI-TAG-008)",
            "simplify the selector"});
        return CombinedResult{std::nullopt, std::move(diags)};
    }

    const std::size_t at = trimmed.find('@'); // the first '@' splits (§9.2.3)
    const std::string pattern_text =
        at == std::string::npos ? trimmed : trimmed.substr(0, at);
    auto pattern = parse_event_pattern(pattern_text, original, diags, 0);
    if (!pattern)
        return CombinedResult{std::nullopt, std::move(diags)};

    CombinedSelector sel;
    sel.event = std::move(*pattern);
    sel.normalized_text = trimmed;

    if (at != std::string::npos) {
        CompileResult q = compile_query(trimmed.substr(at + 1), types);
        for (Diagnostic& d : q.diagnostics)
            diags.push_back(std::move(d));
        if (!q.ok())
            return CombinedResult{std::nullopt, std::move(diags)};
        sel.query = std::move(*q.matcher);
    }
    return CombinedResult{std::move(sel), std::move(diags)};
}

CompileResult compile_widget_targeting(std::string_view text,
                                       const TypeRegistry* types) {
    // AVUI-TAG-012: in widget-targeting surfaces the event-pattern component
    // of a combined selector must be '*' or absent.
    const std::size_t at = text.find('@');
    if (at == std::string_view::npos)
        return compile_query(text, types);
    std::string_view left = text.substr(0, at);
    auto is_ws = [](char ch) { return ch == ' ' || ch == '\t'; };
    while (!left.empty() && is_ws(left.front())) left.remove_prefix(1);
    while (!left.empty() && is_ws(left.back())) left.remove_suffix(1);
    if (left != "*") {
        CompileResult r;
        r.normalized_text = std::string(text);
        r.diagnostics.push_back(Diagnostic{
            DiagSeverity::Error, "tag.query.widget_targeting",
            std::string(text), at,
            "event pattern '" + std::string(left) +
                "' cannot narrow widget membership (AVUI-TAG-012)",
            "use '*' or drop the event-pattern part, e.g. *@prod,!deprecated"});
        return r;
    }
    return compile_query(text.substr(at + 1), types);
}

} // namespace avui::tags
