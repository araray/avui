// Layout units implementation (§5.4.1, AVUI-LAY-001).
//
// User-visible messages are catalog messages (AVUI-I18N-001/002): call sites
// pass stable language-neutral message IDs with typed named arguments, and
// the text renders through the embedded English domain catalog
// (i18n_units_catalog.hpp, parity-checked against the canonical English
// catalog by python/tests/test_domain_messages.py). Formatting is bounded
// and ASCII-safe (AsciiLocalization); it never reads or mutates the process
// locale (AVUI-I18N-004).
#include <avui/layout/units.hpp>

#include <algorithm>
#include <string_view>
#include <vector>

#include <avui/i18n/catalog.hpp>
#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>

#include "i18n_units_catalog.hpp"

namespace avui::layout {
namespace {

// English formatter over the embedded domain catalog. Function-local statics:
// the catalog and formatter are immutable after load, and magic statics make
// first use thread-safe. Never touches the process locale.
std::string translate(std::string_view message_id,
                      const i18n::MessageArguments& args = {}) {
    static const i18n::AsciiLocalization localization;
    static const i18n::CatalogChain chain(std::vector<i18n::Catalog>{
        i18n::Catalog::from_json_text(detail::kLayoutUnitsCatalogJson)});
    static const i18n::Formatter formatter(chain, localization,
                                           i18n::Locale::parse("en"));
    return formatter.format(message_id, args).text;
}

[[noreturn]] void fail(const std::string& msg) { throw UnitError(msg); }

std::int32_t checked(const char* what, std::int32_t v, std::int32_t lo,
                     std::int32_t hi) {
    if (v < lo || v > hi) {
        fail(translate("layout.units.value_out_of_range",
                       {{"name", i18n::Argument::text(what)},
                        {"value", i18n::Argument::number(v)},
                        {"minimum", i18n::Argument::number(lo)},
                        {"maximum", i18n::Argument::number(hi)}}));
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
    [[noreturn]] void error(const std::string& reason) const {
        fail(translate("layout.units.invalid_length",
                       {{"text", i18n::Argument::text(std::string(s))},
                        {"position",
                         i18n::Argument::number(static_cast<double>(pos))},
                        {"reason", i18n::Argument::text(reason)}}));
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
            error(translate("layout.units.reason.expected_integer"));
        }
        // No sign, no fraction: fractional results never reach geometry.
        long long v = 0;
        for (std::size_t i = start; i < pos; ++i) {
            v = v * 10 + (s[i] - '0');
            if (v > 2'000'000'000LL) {
                error(translate("layout.units.reason.integer_out_of_range"));
            }
        }
        return static_cast<std::int32_t>(v);
    }

    void expect(char c, const char* what) {
        skip_ws();
        if (peek() != c) {
            error(translate(
                "layout.units.reason.expected_character",
                {{"character", i18n::Argument::text(std::string("'") + c + "'")},
                 {"context", i18n::Argument::text(what)}}));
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
        error(translate("layout.units.reason.expected_bound"));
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
                error(translate("layout.units.reason.star_shorthand"));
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
                error(translate("layout.units.minmax_nest"));
            }
            Length inner = length(1);
            if (inner.kind == LengthKind::MinMax) {
                error(translate("layout.units.minmax_nest"));
            }
            expect(',', "between minmax inner unit and minimum");
            const Bound lo = bound();
            expect(',', "between minmax bounds");
            const Bound hi = bound();
            expect(')', "closing minmax()");
            return Length::minmax(std::move(inner), lo, hi);
        }
        error(translate("layout.units.reason.expected_unit"));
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
        fail(translate("layout.units.minmax_clamp"));
    }
    if (lo.unit == hi.unit && lo.value > hi.value) {
        fail(translate("layout.units.minmax_order"));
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
        fail(translate("layout.units.empty_spelling"));
    }
    Length l = p.length(0);
    p.skip_ws();
    if (p.pos != text.size()) {
        p.error(translate("layout.units.trailing_characters"));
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
        fail(translate("layout.units.no_standalone_resolution",
                       {{"length", i18n::Argument::text(to_string(l))}}));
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
        fail(translate("layout.units.json_spelling_required"));
    }
    return parse_length(j.get<std::string>());
}

} // namespace avui::layout
