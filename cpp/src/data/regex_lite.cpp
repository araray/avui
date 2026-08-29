// Budget-bounded regex engine implementation — AVUI-DAT-021/022.
// Backtracking VM with an explicit stack (no recursion proportional to
// input length), journaled capture/progress slots, and a per-record step
// budget: exhaustion aborts the match with budget_exceeded — a diagnostic,
// never a hang (file 06 §7.4.1 cross-cutting rule).
#include <avui/data/regex_lite.hpp>

#include <algorithm>
#include <memory>

#include <avui/text/utf8.hpp>

namespace avui::data {

using Op = BudgetRegex::Op;

bool BudgetRegex::ClassSet::contains(char32_t c) const {
    std::size_t lo = 0, hi = ranges.size();
    bool found = false;
    while (lo < hi) {
        const std::size_t mid = (lo + hi) / 2;
        if (c < ranges[mid].first) {
            hi = mid;
        } else if (c > ranges[mid].second) {
            lo = mid + 1;
        } else {
            found = true;
            break;
        }
    }
    return found != negated;
}

namespace {

bool is_word_char(char32_t c) {
    return (c >= U'0' && c <= U'9') || (c >= U'A' && c <= U'Z') ||
           (c >= U'a' && c <= U'z') || c == U'_';
}

// --- AST ---

enum class NodeKind : std::uint8_t {
    Empty,
    Literal,
    Any,
    Class,
    Concat,
    Alt,
    Rep,   // min/max/lazy; max == kInf → unbounded
    Group, // capturing
    Bol,
    Eol,
    WordB,
};

constexpr std::uint32_t kInf = 0xFFFFFFFFu;

struct Node {
    NodeKind kind = NodeKind::Empty;
    std::vector<std::unique_ptr<Node>> kids;
    char32_t ch = 0;                // Literal
    std::uint32_t class_idx = 0;    // Class
    std::uint32_t min = 0, max = 0; // Rep
    bool lazy = false;              // Rep
    std::uint32_t group = 0;        // Group (1-based)
};

std::unique_ptr<Node> make_node(NodeKind kind) {
    auto n = std::make_unique<Node>();
    n->kind = kind;
    return n;
}

std::unique_ptr<Node> clone(const Node& n) {
    auto out = make_node(n.kind);
    out->ch = n.ch;
    out->class_idx = n.class_idx;
    out->min = n.min;
    out->max = n.max;
    out->lazy = n.lazy;
    out->group = n.group;
    out->kids.reserve(n.kids.size());
    for (const auto& k : n.kids) {
        out->kids.push_back(clone(*k));
    }
    return out;
}

std::unique_ptr<Node> make_concat(std::unique_ptr<Node> a,
                                  std::unique_ptr<Node> b) {
    auto n = make_node(NodeKind::Concat);
    n->kids.push_back(std::move(a));
    n->kids.push_back(std::move(b));
    return n;
}

std::unique_ptr<Node> make_rep(std::uint32_t min, std::uint32_t max,
                               bool lazy, std::unique_ptr<Node> child) {
    auto n = make_node(NodeKind::Rep);
    n->min = min;
    n->max = max;
    n->lazy = lazy;
    n->kids.push_back(std::move(child));
    return n;
}

// --- parser (recursive descent over code points) ---

struct RegexParser {
    explicit RegexParser(std::u32string pat) : pat(std::move(pat)) {}

    std::u32string pat;
    std::size_t pos = 0;
    std::vector<BudgetRegex::ClassSet> classes;
    std::map<std::string, std::uint32_t> named; // name → group index
    std::uint32_t groups = 0;
    std::string error;
    std::size_t error_pos = 0;

    bool fail(std::string msg, std::size_t p) {
        error = std::move(msg);
        error_pos = p;
        return false;
    }
    bool at_end() const { return pos >= pat.size(); }
    char32_t peek() const { return at_end() ? 0 : pat[pos]; }
    char32_t take() { return pat[pos++]; }
    bool eat(char32_t c) {
        if (peek() == c) {
            ++pos;
            return true;
        }
        return false;
    }

    std::unique_ptr<Node> class_node(std::uint32_t idx) {
        auto n = make_node(NodeKind::Class);
        n->class_idx = idx;
        return n;
    }

    std::uint32_t add_class(std::vector<std::pair<char32_t, char32_t>> ranges,
                            bool negated) {
        BudgetRegex::ClassSet set;
        set.ranges = std::move(ranges);
        set.negated = negated;
        classes.push_back(std::move(set));
        return static_cast<std::uint32_t>(classes.size() - 1);
    }

    // Escape sequence; `ranges` != nullptr means we are inside a class.
    bool parse_escape(std::unique_ptr<Node>& out,
                      std::vector<std::pair<char32_t, char32_t>>* ranges) {
        const std::size_t at = pos;
        if (at_end()) {
            return fail("trailing backslash", at);
        }
        const char32_t c = take();
        const bool in_class = ranges != nullptr;
        const auto class_ranges = [&]() -> std::vector<std::pair<char32_t, char32_t>> {
            switch (c) {
            case U'd': return {{U'0', U'9'}};
            case U'w': return {{U'0', U'9'}, {U'A', U'Z'}, {U'_', U'_'}, {U'a', U'z'}};
            case U's': return {{U'\t', U'\t'}, {U'\n', U'\n'}, {0x0B, 0x0C},
                               {U'\r', U'\r'}, {U' ', U' '}};
            default: return {};
            }
        };
        switch (c) {
        case U'd': case U'w': case U's': {
            auto r = class_ranges();
            if (in_class) {
                ranges->insert(ranges->end(), r.begin(), r.end());
            } else {
                out = class_node(add_class(std::move(r), false));
            }
            return true;
        }
        case U'D': case U'W': case U'S':
            if (in_class) {
                return fail("negated class escapes not supported inside []", at);
            }
            out = class_node(add_class(class_ranges(), true));
            return true;
        case U'n': out = make_node(NodeKind::Literal); out->ch = U'\n'; return true;
        case U't': out = make_node(NodeKind::Literal); out->ch = U'\t'; return true;
        case U'r': out = make_node(NodeKind::Literal); out->ch = U'\r'; return true;
        case U'b':
            if (in_class) {
                ranges->push_back({0x08, 0x08});
                return true;
            }
            out = make_node(NodeKind::WordB);
            return true;
        default:
            // Quoted punctuation / any other char is literal.
            if (in_class) {
                ranges->push_back({c, c});
                return true;
            }
            out = make_node(NodeKind::Literal);
            out->ch = c;
            return true;
        }
    }

    bool parse_class(std::unique_ptr<Node>& out) {
        const std::size_t at = pos - 1; // '[' consumed
        const bool negated = eat(U'^');
        std::vector<std::pair<char32_t, char32_t>> ranges;
        bool first = true;
        while (!at_end()) {
            if (peek() == U']' && !first) {
                take();
                std::sort(ranges.begin(), ranges.end());
                std::vector<std::pair<char32_t, char32_t>> merged;
                for (const auto& r : ranges) {
                    if (!merged.empty() && merged.back().second + 1 >= r.first) {
                        merged.back().second =
                            std::max(merged.back().second, r.second);
                    } else {
                        merged.push_back(r);
                    }
                }
                out = class_node(add_class(std::move(merged), negated));
                return true;
            }
            first = false;
            if (peek() == U'\\') {
                take();
                if (!parse_escape(out, &ranges)) {
                    return false;
                }
                continue;
            }
            const char32_t lo = take();
            if (peek() == U'-' && pos + 1 < pat.size() && pat[pos + 1] != U']') {
                take(); // '-'
                const char32_t hi = take();
                if (hi < lo) {
                    return fail("inverted class range", pos);
                }
                ranges.push_back({lo, hi});
            } else {
                ranges.push_back({lo, lo});
            }
        }
        return fail("unterminated character class", at);
    }

    bool parse_group(std::unique_ptr<Node>& out) {
        const std::size_t at = pos - 1; // '(' consumed
        std::uint32_t group = 0;        // 0 = non-capturing
        if (eat(U'?')) {
            if (eat(U':')) {
                group = 0;
            } else {
                eat(U'P');
                if (!eat(U'<')) {
                    return fail("unsupported group flags (use (?:...) or "
                                "(?P<name>...))", at);
                }
                std::string name;
                while (!at_end() && peek() != U'>') {
                    const char32_t c = take();
                    if (c > 0x7F) {
                        return fail("non-ASCII group name", at);
                    }
                    name.push_back(static_cast<char>(c));
                }
                if (!eat(U'>') || name.empty()) {
                    return fail("malformed named group", at);
                }
                group = ++groups;
                if (named.find(name) != named.end()) {
                    return fail("duplicate group name '" + name + "'", at);
                }
                named[name] = group;
            }
        } else {
            group = ++groups;
        }
        std::unique_ptr<Node> inner;
        if (!parse_alt(inner)) {
            return false;
        }
        if (!eat(U')')) {
            return fail("unterminated group", at);
        }
        if (group == 0) {
            out = std::move(inner);
            return true;
        }
        auto g = make_node(NodeKind::Group);
        g->group = group;
        g->kids.push_back(std::move(inner));
        out = std::move(g);
        return true;
    }

    bool parse_atom(std::unique_ptr<Node>& out) {
        if (at_end()) {
            out = make_node(NodeKind::Empty);
            return true;
        }
        switch (peek()) {
        case U'(': take(); return parse_group(out);
        case U'[': take(); return parse_class(out);
        case U'.': take(); out = make_node(NodeKind::Any); return true;
        case U'^': take(); out = make_node(NodeKind::Bol); return true;
        case U'$': take(); out = make_node(NodeKind::Eol); return true;
        case U'\\': take(); return parse_escape(out, nullptr);
        case U'*': case U'+': case U'?':
            return fail("quantifier without an atom", pos);
        default: {
            const char32_t c = take();
            out = make_node(NodeKind::Literal);
            out->ch = c;
            return true;
        }
        }
    }

    // Expand a counted/greedy quantifier over `atom` (consumes it).
    std::unique_ptr<Node> expand_rep(std::unique_ptr<Node> atom,
                                     std::uint32_t min, std::uint32_t max,
                                     bool lazy) {
        if (min == 0 && max == kInf) {
            return make_rep(0, kInf, lazy, std::move(atom)); // X*
        }
        if (min == 0 && max == 1) {
            return make_rep(0, 1, lazy, std::move(atom)); // X?
        }
        auto concat = make_node(NodeKind::Concat);
        for (std::uint32_t i = 0; i < min; ++i) {
            concat->kids.push_back(clone(*atom));
        }
        if (max == kInf) {
            // X+ and X{m,}: trailing unbounded star over a clone.
            concat->kids.push_back(make_rep(0, kInf, lazy, std::move(atom)));
        } else {
            // Nested optionals preserve greediness: a{2,4} = a a (a (a)?)?
            const std::uint32_t optional = max - min;
            std::unique_ptr<Node> tail;
            for (std::uint32_t i = 0; i < optional; ++i) {
                if (tail) {
                    tail = make_rep(0, 1, lazy,
                                    make_concat(clone(*atom), std::move(tail)));
                } else {
                    tail = make_rep(0, 1, lazy, clone(*atom));
                }
            }
            if (tail) {
                concat->kids.push_back(std::move(tail));
            }
        }
        if (concat->kids.empty()) {
            return make_node(NodeKind::Empty);
        }
        if (concat->kids.size() == 1) {
            return std::move(concat->kids.front());
        }
        return concat;
    }

    bool parse_repeat(std::unique_ptr<Node>& out) {
        if (!parse_atom(out)) {
            return false;
        }
        bool quantified = false;
        for (;;) {
            std::uint32_t min = 0, max = 0;
            bool is_quant = true;
            switch (peek()) {
            case U'*': take(); min = 0; max = kInf; break;
            case U'+': take(); min = 1; max = kInf; break;
            case U'?': take(); min = 0; max = 1; break;
            case U'{': {
                const std::size_t at = pos;
                take();
                const auto number = [this, at](std::uint32_t& value,
                                               bool& have) {
                    have = false;
                    value = 0;
                    while (!at_end() && peek() >= U'0' && peek() <= U'9') {
                        value = value * 10 +
                                static_cast<std::uint32_t>(take() - U'0');
                        have = true;
                        if (value > BudgetRegex::kMaxRepeat) {
                            return false;
                        }
                    }
                    if (value > BudgetRegex::kMaxRepeat) {
                        return false;
                    }
                    (void)at;
                    return true;
                };
                bool have_lo = false;
                if (!number(min, have_lo) || !have_lo) {
                    return fail("malformed {m,n} repeat (or repeat above the "
                                "bounded maximum)", at);
                }
                if (eat(U',')) {
                    if (peek() == U'}') {
                        max = kInf;
                    } else {
                        bool have_hi = false;
                        if (!number(max, have_hi) || !have_hi) {
                            return fail("malformed {m,n} repeat", at);
                        }
                    }
                } else {
                    max = min;
                }
                if (!eat(U'}')) {
                    return fail("malformed {m,n} repeat", at);
                }
                if (max != kInf && max < min) {
                    return fail("inverted {m,n} repeat", at);
                }
                break;
            }
            default:
                is_quant = false;
                break;
            }
            if (!is_quant) {
                break;
            }
            if (quantified) {
                return fail("multiple quantifiers on one atom", pos);
            }
            const bool lazy = eat(U'?');
            out = expand_rep(std::move(out), min, max, lazy);
            quantified = true;
        }
        return true;
    }

    bool parse_concat(std::unique_ptr<Node>& out) {
        auto concat = make_node(NodeKind::Concat);
        while (!at_end() && peek() != U'|' && peek() != U')') {
            std::unique_ptr<Node> piece;
            if (!parse_repeat(piece)) {
                return false;
            }
            concat->kids.push_back(std::move(piece));
        }
        if (concat->kids.empty()) {
            out = make_node(NodeKind::Empty);
        } else if (concat->kids.size() == 1) {
            out = std::move(concat->kids.front());
        } else {
            out = std::move(concat);
        }
        return true;
    }

    bool parse_alt(std::unique_ptr<Node>& out) {
        if (!parse_concat(out)) {
            return false;
        }
        if (peek() != U'|') {
            return true;
        }
        auto alt = make_node(NodeKind::Alt);
        alt->kids.push_back(std::move(out));
        while (eat(U'|')) {
            std::unique_ptr<Node> branch;
            if (!parse_concat(branch)) {
                return false;
            }
            alt->kids.push_back(std::move(branch));
        }
        out = std::move(alt);
        return true;
    }
};

// --- compiler: AST → backtracking VM program ---
// Split{a, b} tries a first, then b (b is pushed on the backtrack stack).
// Progress{slot} fails when the loop made no progress since the slot was
// last set (empty-loop guard for X*); slots are journaled like captures.

struct Compiler {
    std::vector<BudgetRegex::Instr>& prog;
    std::uint32_t capture_slots;  // 2 × (group_count + 1)
    std::uint32_t guards = 0;     // Progress slots allocated so far

    std::uint32_t emit(Op op, std::uint32_t a = 0, std::uint32_t b = 0) {
        prog.push_back(BudgetRegex::Instr{op, a, b});
        return static_cast<std::uint32_t>(prog.size() - 1);
    }

    void emit_node(const Node& n) {
        switch (n.kind) {
        case NodeKind::Empty:
            break;
        case NodeKind::Literal:
            emit(Op::Char, static_cast<std::uint32_t>(n.ch));
            break;
        case NodeKind::Any:
            emit(Op::Any);
            break;
        case NodeKind::Class:
            emit(Op::Class, n.class_idx);
            break;
        case NodeKind::Bol:
            emit(Op::Bol);
            break;
        case NodeKind::Eol:
            emit(Op::Eol);
            break;
        case NodeKind::WordB:
            emit(Op::WordB);
            break;
        case NodeKind::Group:
            emit(Op::Save, n.group * 2);
            emit_node(*n.kids.front());
            emit(Op::Save, n.group * 2 + 1);
            break;
        case NodeKind::Concat:
            for (const auto& k : n.kids) {
                emit_node(*k);
            }
            break;
        case NodeKind::Alt: {
            std::vector<std::uint32_t> end_jumps;
            for (std::size_t i = 0; i < n.kids.size(); ++i) {
                if (i + 1 < n.kids.size()) {
                    const std::uint32_t split =
                        emit(Op::Split, 0, 0); // a patched to branch, b to next
                    const std::uint32_t branch =
                        static_cast<std::uint32_t>(prog.size());
                    emit_node(*n.kids[i]);
                    end_jumps.push_back(emit(Op::Jmp, 0));
                    prog[split].a = branch;
                    prog[split].b = static_cast<std::uint32_t>(prog.size());
                } else {
                    emit_node(*n.kids[i]);
                }
            }
            const std::uint32_t end =
                static_cast<std::uint32_t>(prog.size());
            for (const std::uint32_t j : end_jumps) {
                prog[j].a = end;
            }
            break;
        }
        case NodeKind::Rep: {
            // After AST expansion only X* (0..∞) and X? (0..1) remain.
            if (n.max == 1) {
                const std::uint32_t split = emit(Op::Split, 0, 0);
                const std::uint32_t body =
                    static_cast<std::uint32_t>(prog.size());
                emit_node(*n.kids.front());
                const std::uint32_t exit_pc =
                    static_cast<std::uint32_t>(prog.size());
                prog[split].a = n.lazy ? exit_pc : body;
                prog[split].b = n.lazy ? body : exit_pc;
                break;
            }
            // X*: L1: Split(body, exit); body: Progress g; <X>; Jmp L1; exit:
            const std::uint32_t guard = capture_slots + guards++;
            const std::uint32_t head = emit(Op::Split, 0, 0);
            const std::uint32_t body =
                static_cast<std::uint32_t>(prog.size());
            emit(Op::Progress, guard);
            emit_node(*n.kids.front());
            emit(Op::Jmp, head);
            const std::uint32_t exit_pc =
                static_cast<std::uint32_t>(prog.size());
            prog[head].a = n.lazy ? exit_pc : body;
            prog[head].b = n.lazy ? body : exit_pc;
            break;
        }
        }
    }
};

} // namespace

bool BudgetRegex::compile(std::string_view pattern, BudgetRegex& out,
                          CompileError& error, bool multiline) {
    RegexParser parser(text::decode_to_utf32(pattern));
    std::unique_ptr<Node> root;
    if (!parser.parse_alt(root) || !parser.at_end()) {
        error.message = parser.error.empty()
                            ? "trailing ')' in pattern"
                            : std::move(parser.error);
        error.position = parser.error_pos;
        return false;
    }

    BudgetRegex result;
    result.pattern_ = std::string(pattern);
    result.classes_ = std::move(parser.classes);
    result.named_slots_ = std::move(parser.named);
    result.group_count_ = parser.groups;
    result.multiline_ = multiline;

    Compiler compiler{result.prog_, 2 * (parser.groups + 1), 0};
    compiler.emit(Op::Save, 0); // group 0 = whole match
    compiler.emit_node(*root);
    compiler.emit(Op::Save, 1);
    compiler.emit(Op::Match);
    result.guard_count_ = compiler.guards;

    out = std::move(result);
    out.prog_.shrink_to_fit();
    return true;
}

BudgetRegex::MatchResult BudgetRegex::search(std::string_view subject,
                                             std::uint64_t budget) const {
    MatchResult result;
    const std::u32string text = text::decode_to_utf32(subject);
    const std::size_t n = text.size();
    const std::uint64_t step_limit =
        budget == 0 ? kDefaultBudget : budget;

    const std::size_t slot_count =
        2 * (static_cast<std::size_t>(group_count_) + 1) + guard_count_;

    // Explicit-stack backtracking state (heap; never the call stack, so a
    // long subject cannot overflow the call stack).
    struct Frame {
        std::uint32_t pc;
        std::size_t sp;
        std::size_t journal_mark;
    };
    std::vector<std::int64_t> slots(slot_count, -1);
    std::vector<std::pair<std::uint32_t, std::int64_t>> journal;
    std::vector<Frame> backtrack;
    std::uint64_t steps = 0;

    const auto run_from = [&](std::size_t start) -> bool {
        std::fill(slots.begin(), slots.end(), -1);
        journal.clear();
        backtrack.clear();
        std::uint32_t pc = 0;
        std::size_t sp = start;
        for (;;) {
            if (++steps > step_limit) {
                result.budget_exceeded = true;
                return false;
            }
            const Instr& in = prog_[pc];
            bool fail = false;
            switch (in.op) {
            case Op::Char:
                if (sp < n && text[sp] == static_cast<char32_t>(in.a)) {
                    ++sp;
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            case Op::Any:
                if (sp < n && text[sp] != U'\n') {
                    ++sp;
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            case Op::Class:
                if (sp < n && classes_[in.a].contains(text[sp])) {
                    ++sp;
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            case Op::Bol:
                if (sp == 0 || (multiline_ && text[sp - 1] == U'\n')) {
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            case Op::Eol:
                if (sp == n || (multiline_ && text[sp] == U'\n')) {
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            case Op::WordB: {
                const bool left = sp > 0 && is_word_char(text[sp - 1]);
                const bool right = sp < n && is_word_char(text[sp]);
                if (left != right) {
                    ++pc;
                } else {
                    fail = true;
                }
                break;
            }
            case Op::Save:
            case Op::Progress: {
                std::int64_t& slot = slots[in.a];
                if (in.op == Op::Progress &&
                    slot == static_cast<std::int64_t>(sp)) {
                    fail = true; // empty-loop guard (X* made no progress)
                    break;
                }
                journal.emplace_back(in.a, slot);
                slot = static_cast<std::int64_t>(sp);
                ++pc;
                break;
            }
            case Op::Jmp:
                pc = in.a;
                break;
            case Op::Split:
                backtrack.push_back(Frame{in.b, sp, journal.size()});
                pc = in.a;
                break;
            case Op::Match:
                result.matched = true;
                result.start = start;
                result.end = sp;
                return true;
            }
            if (fail) {
                if (backtrack.empty()) {
                    return false;
                }
                const Frame frame = backtrack.back();
                backtrack.pop_back();
                pc = frame.pc;
                sp = frame.sp;
                // Undo journaled slot writes since the frame was pushed.
                while (journal.size() > frame.journal_mark) {
                    const auto [slot, old] = journal.back();
                    slots[slot] = old;
                    journal.pop_back();
                }
            }
        }
    };

    for (std::size_t start = 0; start <= n; ++start) {
        if (run_from(start)) {
            break;
        }
        if (result.budget_exceeded) {
            return result;
        }
    }
    if (!result.matched) {
        return result;
    }

    // Span → UTF-8 extraction.
    const auto slice = [&](std::size_t lo, std::size_t hi) {
        std::string out;
        for (std::size_t i = lo; i < hi; ++i) {
            text::encode_one(text[i], out);
        }
        return out;
    };
    result.matched_text = slice(result.start, result.end);
    result.groups.resize(group_count_);
    for (std::uint32_t g = 1; g <= group_count_; ++g) {
        const std::int64_t lo = slots[2 * g];
        const std::int64_t hi = slots[2 * g + 1];
        if (lo >= 0 && hi >= lo) {
            result.groups[g - 1] =
                std::make_pair(static_cast<std::size_t>(lo),
                               static_cast<std::size_t>(hi));
        }
    }
    for (const auto& [name, g] : named_slots_) {
        const std::int64_t lo = slots[2 * g];
        const std::int64_t hi = slots[2 * g + 1];
        if (lo >= 0 && hi >= lo) {
            result.named[name] = slice(static_cast<std::size_t>(lo),
                                       static_cast<std::size_t>(hi));
        }
    }
    return result;
}

} // namespace avui::data
