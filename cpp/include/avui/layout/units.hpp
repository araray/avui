// AVUI layout units — the six track/constraint length units of §5.4.1
// (AVUI-LAY-001): cells(n), percent(p), fr(w) with `*` = 1fr, auto, fill,
// and minmax(min, max) bounding any of the other units with bounds in cells
// or percent. All units resolve to non-negative integers before arrangement;
// fractional results never reach geometry (§5.4.3).
//
// Length is a plain value type plus a parser for the declarative data form
// (the `avui.app/v1` loader of file 07/12 consumes these spellings, M4).
// Backend-neutral, no terminal I/O.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::layout {

// Typed unit error (grammar or value-range violation); carries the offending
// text like the M2a/M2b diagnostics style.
class UnitError : public Error {
public:
  explicit UnitError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.layout_error";
            options.scope = ErrorScope::View;
            options.remediation = "Correct the layout value or constraints.";
            return options;
        }()) {}
};

enum class LengthKind : std::uint8_t { Cells, Percent, Fr, Auto, Fill, MinMax };

// Value bounds (bounded-everything, P-7): generous caps that keep percent
// math in int64 range and reject nonsense at parse time.
inline constexpr std::int32_t kMaxCellsValue = 1'000'000;
inline constexpr std::int32_t kMaxPercentValue = 10'000; // >100 allowed:
                                                         // over-constraint is
                                                         // a shrink problem
inline constexpr std::int32_t kMaxFrWeight = 10'000;

// A minmax bound: cells or percent only (§5.4.1).
struct Bound {
    enum class Unit : std::uint8_t { Cells, Percent } unit = Unit::Cells;
    std::int32_t value = 0;
};

inline bool operator==(const Bound& a, const Bound& b) {
    return a.unit == b.unit && a.value == b.value;
}
inline bool operator!=(const Bound& a, const Bound& b) { return !(a == b); }

// Flat value type: a MinMax payload stores its inner unit inline (the inner
// unit may not itself be MinMax — minmax clamps one of the other five,
// §5.4.1), so no recursion is possible.
struct Length {
    LengthKind kind = LengthKind::Cells;
    std::int32_t value = 0; // Cells: n; Percent: p; Fr: weight

    // MinMax payload (meaningful only when kind == MinMax):
    LengthKind inner_kind = LengthKind::Auto; // any kind except MinMax
    std::int32_t inner_value = 0;
    Bound min{};
    Bound max{};

    static Length cells(std::int32_t n);   // throws UnitError out of range
    static Length percent(std::int32_t p); // [0, kMaxPercentValue]
    static Length fr(std::int32_t w);      // [1, kMaxFrWeight]
    static Length auto_() { return Length{LengthKind::Auto, 0}; }
    static Length fill() { return Length{LengthKind::Fill, 0}; }
    // inner: any of the other five units; min <= max after same-unit
    // comparison (cross-unit min<=max is validated at resolution).
    static Length minmax(Length inner, Bound min, Bound max);

    bool is_minmax() const { return kind == LengthKind::MinMax; }
    // The effective (unwrapped) kind: inner kind for MinMax.
    LengthKind effective_kind() const {
        return kind == LengthKind::MinMax ? inner_kind : kind;
    }
    std::int32_t effective_value() const {
        return kind == LengthKind::MinMax ? inner_value : value;
    }
};

inline bool operator==(const Length& a, const Length& b) {
    return a.kind == b.kind && a.value == b.value &&
           a.inner_kind == b.inner_kind && a.inner_value == b.inner_value &&
           a.min == b.min && a.max == b.max;
}
inline bool operator!=(const Length& a, const Length& b) { return !(a == b); }

// --- Parsing (§5.4.1 spellings; the future declarative loader's data form) ---
//
//   cells(n) | percent(p) | fr(w) | `*` (= 1fr) | auto | fill
//   | minmax(<inner>, cells(n) | percent(p), cells(n) | percent(p))
//
// Whitespace-free canonical form; leading/trailing ASCII whitespace around
// the whole text and around minmax commas is tolerated. Anything else throws
// UnitError (never truncation, never reinterpretation).
Length parse_length(std::string_view text); // throws UnitError

// Canonical spelling (parse_length(to_string(l)) round-trips).
std::string to_string(const Length& l);
std::string to_string(const Bound& b);

// --- Resolution ---
//
// Standalone resolution covers the non-distributive units (cells, percent,
// minmax of those) against an available extent (AVUI-LAY-001: non-negative
// integer results; percent is floor(p * available / 100), §5.4.3). Auto,
// fr, and fill have no standalone resolution — they are resolved by the
// distribution algorithm (distribute.hpp) and throw UnitError here.
std::int32_t resolve_absolute(const Length& l, std::int32_t available);
std::int32_t resolve_bound(const Bound& b, std::int32_t available);

// JSON form for inspection records / future declarative documents: the
// canonical spelling as a string ("cells(3)", "minmax(auto, cells(1), ...)").
nlohmann::json to_json(const Length& l);
Length length_from_json(const nlohmann::json& j); // throws UnitError

} // namespace avui::layout
