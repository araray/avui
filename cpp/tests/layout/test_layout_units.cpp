// Layout units tests (§5.4.1, AVUI-LAY-001): parsing of the six data-form
// spellings, resolution to non-negative integers, rounding rules, canonical
// string round-trips, and the JSON form used by inspection records.
#include <gtest/gtest.h>

#include <string>

#include <avui/layout/units.hpp>

namespace avui::layout {
namespace {

TEST(LayoutUnits, ParseCells) {
    EXPECT_EQ(parse_length("cells(7)"), Length::cells(7));
    EXPECT_EQ(parse_length("cells(0)"), Length::cells(0));
    EXPECT_EQ(parse_length("  cells(3) "), Length::cells(3)); // outer ws
}

TEST(LayoutUnits, ParsePercentFrShorthands) {
    EXPECT_EQ(parse_length("percent(25)"), Length::percent(25));
    EXPECT_EQ(parse_length("fr(2)"), Length::fr(2));
    EXPECT_EQ(parse_length("*"), Length::fr(1)); // `*` = 1fr (AVUI-LAY-001)
    EXPECT_EQ(parse_length("auto"), Length::auto_());
    EXPECT_EQ(parse_length("fill"), Length::fill());
}

TEST(LayoutUnits, ParseMinMax) {
    const Length l = parse_length("minmax(auto, cells(1), percent(50))");
    ASSERT_EQ(l.kind, LengthKind::MinMax);
    EXPECT_EQ(l.inner_kind, LengthKind::Auto);
    EXPECT_EQ(l.min, (Bound{Bound::Unit::Cells, 1}));
    EXPECT_EQ(l.max, (Bound{Bound::Unit::Percent, 50}));
    // Whitespace around the minmax commas is tolerated.
    EXPECT_EQ(parse_length("minmax( fr(2),cells(1) , cells(4) )"),
              Length::minmax(Length::fr(2), Bound{Bound::Unit::Cells, 1},
                             Bound{Bound::Unit::Cells, 4}));
}

TEST(LayoutUnits, ParseErrors) {
    EXPECT_THROW(parse_length(""), UnitError);
    EXPECT_THROW(parse_length("cells("), UnitError);
    EXPECT_THROW(parse_length("cells(-1)"), UnitError); // no negatives
    EXPECT_THROW(parse_length("cells(3.5)"), UnitError); // never fractional
    EXPECT_THROW(parse_length("fr(0)"), UnitError);      // weight >= 1
    EXPECT_THROW(parse_length("cells(3)x"), UnitError);  // no trailing junk
    EXPECT_THROW(parse_length("window(3)"), UnitError);  // unknown spelling
    EXPECT_THROW(parse_length("*2"), UnitError);         // `*` is complete
    EXPECT_THROW(parse_length("minmax(minmax(auto, cells(1), cells(2)), "
                              "cells(1), cells(2))"),
                 UnitError); // no nesting (§5.4.1)
    EXPECT_THROW(parse_length("minmax(auto, fr(1), cells(2))"),
                 UnitError); // bounds are cells/percent only
    EXPECT_THROW(Length::minmax(Length::auto_(), Bound{Bound::Unit::Cells, 5},
                                Bound{Bound::Unit::Cells, 2}),
                 UnitError); // min > max in the same unit
    EXPECT_THROW(Length::cells(kMaxCellsValue + 1), UnitError);
}

TEST(LayoutUnits, MigratedCatalogMessages) {
    // The user-visible UnitError text is a catalog message (AVUI-I18N-001/002):
    // these expectations record the semantic message ID behind each string.
    const auto message = [](auto&& thunk) {
        try {
            thunk();
        } catch (const UnitError& error) {
            return std::string(error.what());
        }
        return std::string();
    };
    // layout.units.invalid_length + layout.units.reason.expected_character
    EXPECT_EQ(message([] { parse_length("cells(3.5)"); }),
              "invalid length cells(3.5) at character 7: expected ')' "
              "closing cells()");
    // layout.units.value_out_of_range
    EXPECT_EQ(message([] { Length::cells(kMaxCellsValue + 1); }),
              "cells value 1000001 out of range [0, 1000000]");
    // layout.units.minmax_order
    EXPECT_EQ(message([] {
                  Length::minmax(Length::auto_(),
                                 Bound{Bound::Unit::Cells, 5},
                                 Bound{Bound::Unit::Cells, 2});
              }),
              "minmax minimum exceeds maximum");
    // layout.units.empty_spelling
    EXPECT_EQ(message([] { parse_length(""); }), "empty length spelling");
    // layout.units.no_standalone_resolution
    EXPECT_EQ(message([] { resolve_absolute(Length::fill(), 10); }),
              "fill has no standalone resolution");
    // layout.units.json_spelling_required
    EXPECT_EQ(message([] { length_from_json(nlohmann::json(42)); }),
              "length JSON must be a spelling string");
}

TEST(LayoutUnits, ResolveCellsAndPercent) {
    EXPECT_EQ(resolve_absolute(Length::cells(7), 40), 7);
    // percent: floor of the original extent (§5.4.3), int math.
    EXPECT_EQ(resolve_absolute(Length::percent(25), 81), 20);
    EXPECT_EQ(resolve_absolute(Length::percent(33), 10), 3);
    EXPECT_EQ(resolve_absolute(Length::percent(100), 40), 40);
    // Non-negative results even against degenerate extents (AVUI-LAY-001).
    EXPECT_EQ(resolve_absolute(Length::percent(50), 0), 0);
    EXPECT_EQ(resolve_absolute(Length::cells(3), -5), 3);
}

TEST(LayoutUnits, ResolveMinMaxClamps) {
    const Length l = Length::minmax(Length::percent(50),
                                    Bound{Bound::Unit::Cells, 10},
                                    Bound{Bound::Unit::Cells, 20});
    EXPECT_EQ(resolve_absolute(l, 30), 15);  // inside the bounds
    EXPECT_EQ(resolve_absolute(l, 10), 10);  // clamped to min
    EXPECT_EQ(resolve_absolute(l, 100), 20); // clamped to max
    const Length pct_bounds = Length::minmax(Length::cells(5),
                                             Bound{Bound::Unit::Percent, 50},
                                             Bound{Bound::Unit::Percent, 80});
    EXPECT_EQ(resolve_absolute(pct_bounds, 40), 20); // min bound = 50% of 40
}

TEST(LayoutUnits, ResolveDistributiveUnitsThrow) {
    EXPECT_THROW(resolve_absolute(Length::auto_(), 10), UnitError);
    EXPECT_THROW(resolve_absolute(Length::fr(1), 10), UnitError);
    EXPECT_THROW(resolve_absolute(Length::fill(), 10), UnitError);
    EXPECT_THROW(resolve_absolute(
                     Length::minmax(Length::fr(1), Bound{Bound::Unit::Cells, 0},
                                    Bound{Bound::Unit::Cells, 9}),
                     10),
                 UnitError);
}

TEST(LayoutUnits, CanonicalStringRoundTrip) {
    for (const char* spelling :
         {"cells(3)", "percent(40)", "*", "fr(3)", "auto", "fill",
          "minmax(auto, cells(1), percent(50))",
          "minmax(*, cells(2), cells(9))"}) {
        const Length l = parse_length(spelling);
        EXPECT_EQ(to_string(l), spelling) << spelling;
        EXPECT_EQ(parse_length(to_string(l)), l);
    }
}

TEST(LayoutUnits, JsonForm) {
    const Length l = parse_length("minmax(auto, cells(1), percent(50))");
    const nlohmann::json j = to_json(l);
    ASSERT_TRUE(j.is_string());
    EXPECT_EQ(j.get<std::string>(), "minmax(auto, cells(1), percent(50))");
    EXPECT_EQ(length_from_json(j), l);
    EXPECT_THROW(length_from_json(nlohmann::json(42)), UnitError);
}

} // namespace
} // namespace avui::layout
