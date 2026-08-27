// Budget-bounded regular expressions for the data path — file 06 §7.4.1
// (AVUI-DAT-021/022): regex evaluation anywhere in the data path is
// budget-bounded per record; a pattern exceeding the budget aborts the
// parse with a "pattern too slow" run-level error — a diagnostic, never a
// hang (the bounded-everything invariant). std::regex cannot be
// interrupted, so the data path uses this small backtracking engine with an
// explicit step budget instead.
//
// Supported surface (a deliberate subset, matched over Unicode code
// points): literals, `.`, escapes (\d \D \w \W \s \S \t \n \r \b and
// quoted punctuation), classes `[...]` with ranges and `^` negation,
// anchors `^` `$` (line anchors under multiline), greedy and lazy
// quantifiers `*` `+` `?` `{m}` `{m,}` `{m,n}` (n capped, see below),
// groups `(...)`, `(?:...)`, named groups `(?P<name>...)` and
// `(?<name>...)`, alternation `|`. Search semantics (unanchored) unless
// the pattern pins `^`.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace avui::data {

class BudgetRegex {
  public:
    // Per-record default execution budget in VM steps (AVUI-DAT-022).
    static constexpr std::uint64_t kDefaultBudget = 250000;
    // {m,n} expansion cap: bounds the compiled program size (the
    // bounded-everything analogue for patterns).
    static constexpr std::uint32_t kMaxRepeat = 256;

    struct CompileError {
        std::string message;
        std::size_t position = 0; // code-point offset into the pattern
    };

    // Parses and compiles. Returns false with `error` filled on malformed
    // or unsupported constructs.
    static bool compile(std::string_view pattern, BudgetRegex& out,
                        CompileError& error, bool multiline = false);

    struct MatchResult {
        bool matched = false;
        // Set when the per-record budget was exhausted mid-match: the
        // parser turns this into the "pattern too slow" run-level error.
        bool budget_exceeded = false;
        // Overall match span in code-point offsets into the subject.
        std::size_t start = 0;
        std::size_t end = 0;
        std::string matched_text;                 // UTF-8
        std::map<std::string, std::string> named; // named groups (UTF-8)
        // Numbered groups 1..N as code-point spans (nullopt = unset).
        std::vector<std::optional<std::pair<std::size_t, std::size_t>>> groups;
    };

    // Unanchored search over the subject; `budget` bounds VM steps for THIS
    // record (0 → kDefaultBudget).
    MatchResult search(std::string_view subject, std::uint64_t budget = 0) const;

    const std::string& pattern() const { return pattern_; }

    // --- implementation-detail surface (used by the .cpp compiler/VM) ---
    // Backtracking VM over code points (explicit stack, journaled saves).
    enum class Op : std::uint8_t {
        Char,  // arg = code point
        Any,   // any code point except '\n'
        Class, // arg = class index
        Save,  // arg = capture slot
        Progress, // arg = guard slot (empty-loop guard for X*)
        Bol,
        Eol,
        WordB,
        Jmp,   // arg = target pc
        Split, // arg = secondary pc (primary is pc+1)
        Match,
    };
    struct Instr {
        Op op;
        std::uint32_t a = 0;
        std::uint32_t b = 0;
    };
    struct ClassSet {
        std::vector<std::pair<char32_t, char32_t>> ranges; // sorted
        bool negated = false;
        bool contains(char32_t c) const;
    };

    std::string pattern_;
    std::vector<Instr> prog_;
    std::vector<ClassSet> classes_;
    std::map<std::string, std::uint32_t> named_slots_; // name → group index
    std::uint32_t group_count_ = 0;
    std::uint32_t guard_count_ = 0; // Progress (empty-loop guard) slots
    bool multiline_ = false;
};

} // namespace avui::data
