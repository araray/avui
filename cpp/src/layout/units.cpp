// Layout units implementation (§5.4.1, AVUI-LAY-001).
#include <avui/layout/units.hpp>

#include <algorithm>

namespace avui::layout {
namespace {

[[noreturn]] void fail(const std::string& msg) { throw UnitError(msg); }

std::int32_t checked(const char* what, std::int32_t v, std::int32_t lo,
                     std::int32_t hi) {
    if (v < lo || v > hi) {
        fail(std::string("avui::layout: ") + what + " value " +
             std::to_string(v) + " out of range [" + std::to_string(lo) +
             ", " + std::to_string(hi) + "]");
    }
    return v;
}

// --- recursive-descent parser over a whitespace-trimmed spelling ---

struct Parser {
    std::string_view s;
    std::size_t pos = 0;

    void skip_ws() {
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t')) {
            ++pos;
        }
    }
    bool consume(std::string_view word) {
        if (s.substr(pos, word.size()) == word) {
            pos += word.size();
            return true;
        }
        return false;
    }
    char peek() const { return pos < s.size() ? s[pos] : '\0'; }
    [[noreturn]] void error(const std::string& hint) const {
        fail("avui::layout: invalid length '" + std::string(s) + "' at byte " +
             std::to_string(pos) + ": " + hint);
    }

    std::int32_t integer() {
        if (peek() == '+') {
            ++pos; // tolerate a leading plus
        }
        const std::size_t start = pos;
        while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') {
            ++pos;
        }
        if (start == pos) {
            error("expected a non-negative integer");
        }
        // No sign, no fraction: fractional results never reach geometry.
        long long v = 0;
        for (std::size_t i = start; i < pos; ++i) {
            v = v * 10 + (s[i] - '0');
            if (v > 2'000'000'000LL) {
                error("integer literal out of range");
            }
        }
        return static_cast<std::int32_t>(v);
    }

    void expect(char c, const char* what) {
        skip_ws();
        if (peek() != c) {
            error(std::string("expected '") + c + "' " + what);
        }
        ++pos;
    }

    Bound bound() {
        skip_ws();
        if (consume("cells(")) {
            const std::int32_t n = integer();
            expect(')', "closing cells bound");
            return Bound{Bound::Unit::Cells,
                         checked("cells bound", n, 0, kMaxCellsValue)};
        }
        if (consume("percent(")) {
            const std::int32_t p = integer();
            expect(')', "closing percent bound");
            return Bound{Bound::Unit::Percent,
                         checked("percent bound", p, 0, kMaxPercentValue)};
        }
        error("expected a minmax bound: cells(n) or percent(p)");
    }

    Length length(int depth) {
        skip_ws();
        if (consume("cells(")) {
            const std::int32_t n = integer();
            expect(')', "closing cells()");
            return Length::cells(n);
        }
        if (consume("percent(")) {
            const std::int32_t p = integer();
            expect(')', "closing percent()");
            return Length::percent(p);
        }
        if (consume("fr(")) {
            const std::int32_t w = integer();
            expect(')', "closing fr()");
            return Length::fr(w);
        }
        if (consume("*")) {
            if (pos < s.size() && ((s[pos] >= '0' && s[pos] <= '9') ||
                                   s[pos] == '(' || s[pos] == ')')) {
                error("'*' is the complete 1fr shorthand (§5.4.1)");
            }
            return Length::fr(1); // `*` = 1fr (AVUI-LAY-001)
        }
        if (consume("auto")) {
            return Length::auto_();
        }
        if (consume("fill")) {
            return Length::fill();
        }
        if (consume("minmax(")) {
            if (depth > 0) {
                error("minmax may clamp any of the other units but cannot "
                      "nest (§5.4.1)");
            }
            Length inner = length(1);
            if (inner.kind == LengthKind::MinMax) {
                error("minmax cannot nest (§5.4.1)");
            }
            expect(',', "between minmax inner unit and min bound");
            const Bound lo = bound();
            expect(',', "between minmax bounds");
            const Bound hi = bound();
            expect(')', "closing minmax()");
            return Length::minmax(std::move(inner), lo, hi);
        }
        error("expected cells(n), percent(p), fr(w), '*', auto, fill, or "
              "minmax(...)");
    }
};

} // namespace

Length Length::cells(std::int32_t n) {
    return Length{LengthKind::Cells, checked("cells", n, 0, kMaxCellsValue)};
}
Length Length::percent(std::int32_t p) {
    return Length{LengthKind::Percent,
                  checked("percent", p, 0, kMaxPercentValue)};
}
Length Length::fr(std::int32_t w) {
    return Length{LengthKind::Fr, checked("fr weight", w, 1, kMaxFrWeight)};
}
Length Length::minmax(Length inner, Bound lo, Bound hi) {
    if (inner.kind == LengthKind::MinMax) {
        fail("avui::layout: minmax cannot clamp another minmax (§5.4.1)");
    }
    if (lo.unit == hi.unit && lo.value > hi.value) {
        fail("avui::layout: minmax min bound exceeds max bound");
    }
    Length l;
    l.kind = LengthKind::MinMax;
    l.inner_kind = inner.kind;
    l.inner_value = inner.value;
    l.min = lo;
    l.max = hi;
    return l;
}

Length parse_length(std::string_view text) {
    Parser p{text};
    p.skip_ws();
    if (p.pos == text.size()) {
        fail("avui::layout: empty length spelling");
    }
    Length l = p.length(0);
    p.skip_ws();
    if (p.pos != text.size()) {
        p.error("trailing characters after length");
    }
    return l;
}

std::string to_string(const Bound& b) {
    return b.unit == Bound::Unit::Cells ? "cells(" + std::to_string(b.value) + ")"
                                        : "percent(" + std::to_string(b.value) + ")";
}

std::string to_string(const Length& l) {
    const auto spell = [](LengthKind k, std::int32_t v) {
        switch (k) {
        case LengthKind::Cells:
            return "cells(" + std::to_string(v) + ")";
        case LengthKind::Percent:
            return "percent(" + std::to_string(v) + ")";
        case LengthKind::Fr:
            return v == 1 ? std::string("*") : "fr(" + std::to_string(v) + ")";
        case LengthKind::Auto:
            return std::string("auto");
        case LengthKind::Fill:
            return std::string("fill");
        case LengthKind::MinMax:
            break;
        }
        return std::string();
    };
    if (l.kind == LengthKind::MinMax) {
        return "minmax(" + spell(l.inner_kind, l.inner_value) + ", " +
               to_string(l.min) + ", " + to_string(l.max) + ")";
    }
    return spell(l.kind, l.value);
}

std::int32_t resolve_bound(const Bound& b, std::int32_t available) {
    const std::int64_t avail = std::max<std::int64_t>(available, 0);
    std::int64_t v = b.value;
    if (b.unit == Bound::Unit::Percent) {
        v = (v * avail) / 100; // floor of the original extent (§5.4.3)
    }
    return static_cast<std::int32_t>(std::max<std::int64_t>(v, 0));
}

std::int32_t resolve_absolute(const Length& l, std::int32_t available) {
    const LengthKind ek = l.effective_kind();
    std::int64_t v = 0;
    switch (ek) {
    case LengthKind::Cells:
        v = l.effective_value();
        break;
    case LengthKind::Percent:
        v = (static_cast<std::int64_t>(l.effective_value()) *
             std::max<std::int64_t>(available, 0)) /
            100; // floor (§5.4.3)
        break;
    case LengthKind::Auto:
    case LengthKind::Fr:
    case LengthKind::Fill:
        fail("avui::layout: '" + to_string(l) +
             "' has no standalone resolution; it resolves through the "
             "distribution algorithm (§5.4.3)");
    case LengthKind::MinMax:
        break; // unreachable: effective_kind unwraps MinMax
    }
    v = std::max<std::int64_t>(v, 0);
    if (l.kind == LengthKind::MinMax) {
        const std::int64_t lo = resolve_bound(l.min, available);
        const std::int64_t hi = resolve_bound(l.max, available);
        // Plain clamp; a cross-unit inversion (lo > hi after resolution)
        // deterministically resolves to the max bound.
        v = std::min(std::max(v, lo), hi);
    }
    return static_cast<std::int32_t>(v);
}

nlohmann::json to_json(const Length& l) { return to_string(l); }

Length length_from_json(const nlohmann::json& j) {
    if (!j.is_string()) {
        fail("avui::layout: length JSON must be a canonical spelling string");
    }
    return parse_length(j.get<std::string>());
}

} // namespace avui::layout
