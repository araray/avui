// Diff engine: maximal styled runs, absolute moves, gap tolerance 4,
// wide-grapheme footprint rules, and the AVUI-REN-011 correctness invariant
// "apply transaction to old = new exactly" as a seeded property test.
#include <gtest/gtest.h>

#include <random>
#include <string>
#include <vector>

#include <avui/render/diff.hpp>

namespace {

using avui::Attr;
using avui::Canvas;
using avui::Cell;
using avui::Color;
using avui::DamageSet;
using avui::DiffTransaction;
using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;

Cell glyph(const std::string& g, const Style& s = Style{}) {
    Cell c;
    c.grapheme = g;
    c.width = 1;
    c.style = s;
    return c;
}

TEST(RenderDiff, IdenticalFramesProduceEmptyTransaction) {
    Canvas a{Size{20, 4}};
    Canvas b{Size{20, 4}};
    a.set_cell(Point{3, 2}, glyph("q"));
    b.set_cell(Point{3, 2}, glyph("q"));
    const DiffTransaction tx = avui::diff_frames(a, b);
    EXPECT_TRUE(tx.empty());
    EXPECT_EQ(tx.move_count(), 0u);
}

TEST(RenderDiff, SingleChangeIsOneAbsoluteRun) {
    Canvas oldf{Size{20, 4}};
    Canvas newf{Size{20, 4}};
    newf.set_cell(Point{7, 2}, glyph("z"));
    const DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 1u);
    EXPECT_EQ(tx.runs[0].at, (Point{7, 2}));
    ASSERT_EQ(tx.runs[0].cells.size(), 1u);
    EXPECT_EQ(tx.runs[0].cells[0].grapheme, "z");
    apply_transaction(oldf, tx);
    EXPECT_EQ(oldf, newf);
}

TEST(RenderDiff, GapToleranceMergesNearbyChanges) {
    // diff.gap_tolerance = 4 (AVUI-REN-011): gaps of <= 4 unchanged cells
    // merge into one run.
    Canvas oldf{Size{20, 1}};
    Canvas newf{Size{20, 1}};
    newf.set_cell(Point{0, 0}, glyph("a"));
    newf.set_cell(Point{5, 0}, glyph("b")); // gap of 4 -> merged
    DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 1u);
    EXPECT_EQ(tx.runs[0].at, (Point{0, 0}));
    EXPECT_EQ(tx.runs[0].cells.size(), 6u); // unchanged gap cells rewritten

    Canvas newf2{Size{20, 1}};
    newf2.set_cell(Point{0, 0}, glyph("a"));
    newf2.set_cell(Point{6, 0}, glyph("b")); // gap of 5 -> two runs
    tx = avui::diff_frames(oldf, newf2);
    ASSERT_EQ(tx.runs.size(), 2u);
    EXPECT_EQ(tx.runs[0].at, (Point{0, 0}));
    EXPECT_EQ(tx.runs[1].at, (Point{6, 0}));
}

TEST(RenderDiff, MaximalRunsSplitOnStyleChange) {
    Canvas oldf{Size{10, 1}};
    Canvas newf{Size{10, 1}};
    Style red;
    red.fg = Color::named(1);
    newf.set_cell(Point{2, 0}, glyph("a", red));
    newf.set_cell(Point{3, 0}, glyph("b", red));
    newf.set_cell(Point{4, 0}, glyph("c")); // different style: splits the run
    const DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 2u);
    EXPECT_EQ(tx.runs[0].cells.size(), 2u);
    EXPECT_EQ(tx.runs[0].style, red);
    EXPECT_EQ(tx.runs[1].cells.size(), 1u);
    // One absolute move per run: moves never exceed runs (AVUI-REN-011).
    EXPECT_EQ(tx.move_count(), tx.runs.size());
}

TEST(RenderDiff, SpecWideGraphemeWalkthrough) {
    // The §5.2.7 worked example: row y=3, old = A 你(lead) cont b c,
    // new = A x b c blank. One maximal run MOVE(1,3); RUN("xbc ").
    Canvas oldf{Size{5, 5}};
    Canvas newf{Size{5, 5}};
    oldf.set_cell(Point{0, 3}, glyph("A"));
    oldf.set_cell(Point{1, 3}, Cell::wide_lead("你"));
    oldf.set_cell(Point{3, 3}, glyph("b"));
    oldf.set_cell(Point{4, 3}, glyph("c"));

    newf.set_cell(Point{0, 3}, glyph("A"));
    newf.set_cell(Point{1, 3}, glyph("x"));
    newf.set_cell(Point{2, 3}, glyph("b"));
    newf.set_cell(Point{3, 3}, glyph("c"));

    const DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 1u);
    EXPECT_EQ(tx.runs[0].at, (Point{1, 3}));
    ASSERT_EQ(tx.runs[0].cells.size(), 4u);
    EXPECT_EQ(tx.runs[0].cells[0].grapheme, "x");
    EXPECT_EQ(tx.runs[0].cells[1].grapheme, "b");
    EXPECT_EQ(tx.runs[0].cells[2].grapheme, "c");
    EXPECT_EQ(tx.runs[0].cells[3].grapheme, " "); // trailing blank erases the
                                                  // old wide glyph's 2nd half
    apply_transaction(oldf, tx);
    EXPECT_EQ(oldf, newf); // the AVUI-REN-011 invariant
}

TEST(RenderDiff, ExtendsToFullOldFootprint) {
    // Old wide grapheme at 1-2; new frame differs only inside its footprint.
    Canvas oldf{Size{6, 1}};
    Canvas newf{Size{6, 1}};
    oldf.set_cell(Point{1, 0}, Cell::wide_lead("你"));
    newf.set_cell(Point{2, 0}, glyph("b")); // writes over the continuation
    const DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 1u);
    // The region extends left to the lead cell, rewriting the full footprint.
    EXPECT_EQ(tx.runs[0].at, (Point{1, 0}));
    EXPECT_EQ(tx.runs[0].cells.size(), 2u);
    apply_transaction(oldf, tx);
    EXPECT_EQ(oldf, newf);
}

TEST(RenderDiff, NeverSplitsNewWideGrapheme) {
    Canvas oldf{Size{6, 1}};
    Canvas newf{Size{6, 1}};
    oldf.set_cell(Point{1, 0}, glyph("x"));
    oldf.set_cell(Point{2, 0}, glyph("y"));
    newf.set_cell(Point{1, 0}, Cell::wide_lead("世")); // new wide at 1-2
    const DiffTransaction tx = avui::diff_frames(oldf, newf);
    ASSERT_EQ(tx.runs.size(), 1u);
    EXPECT_EQ(tx.runs[0].cells.size(), 2u); // lead + continuation together
    EXPECT_EQ(tx.runs[0].cells[0].width, 2);
    EXPECT_TRUE(tx.runs[0].cells[1].continuation);
    apply_transaction(oldf, tx);
    EXPECT_EQ(oldf, newf);
}

TEST(RenderDiff, DamageRestrictsComparison) {
    Canvas oldf{Size{10, 4}};
    Canvas newf{Size{10, 4}};
    newf.set_cell(Point{1, 1}, glyph("a")); // inside damage
    newf.set_cell(Point{8, 3}, glyph("b")); // outside damage
    DamageSet d{Size{10, 4}};
    d.add(Rect{0, 1, 5, 1});
    const DiffTransaction tx = avui::diff_frames(oldf, newf, d);
    ASSERT_EQ(tx.runs.size(), 1u);
    EXPECT_EQ(tx.runs[0].at, (Point{1, 1}));
}

TEST(RenderDiff, SizeMismatchThrows) {
    Canvas a{Size{10, 4}};
    Canvas b{Size{11, 4}};
    EXPECT_THROW(avui::diff_frames(a, b), std::invalid_argument);
}

// Property test (AVUI-REN-011): over randomized well-formed cell buffers,
// apply(diff(old, new), old) == new exactly. Seeded and deterministic.
TEST(RenderDiff, PropertyApplyDiffReproducesNewFrame) {
    std::mt19937 rng{0xA901};
    const std::vector<std::string> narrow = {" ", "a", "Z", "0", "!", "~"};
    const std::vector<std::string> wide = {"你", "世", "界", "好"};

    auto random_style = [&]() {
        Style s;
        if (rng() % 3 == 0) {
            s.fg = Color::named(static_cast<std::uint8_t>(rng() % 16));
        }
        if (rng() % 3 == 0) {
            s.bg = Color::indexed(static_cast<std::uint8_t>(rng() % 256));
        }
        if (rng() % 4 == 0) {
            s.attrs = s.attrs | Attr::Bold;
        }
        if (rng() % 5 == 0) {
            s.attrs = s.attrs | Attr::Italic;
        }
        return s;
    };

    // Build a well-formed canvas by random wide-aware writes (set_cell
    // maintains the footprint invariants on every write).
    auto random_canvas = [&]() {
        Canvas c{Size{23, 7}};
        const int writes = 30 + static_cast<int>(rng() % 60);
        for (int i = 0; i < writes; ++i) {
            const std::int32_t x = static_cast<std::int32_t>(rng() % 23);
            const std::int32_t y = static_cast<std::int32_t>(rng() % 7);
            const Style s = random_style();
            if (rng() % 4 == 0 && x < 22) {
                c.set_cell(Point{x, y},
                           Cell::wide_lead(wide[rng() % wide.size()], s));
            } else {
                c.set_cell(Point{x, y},
                           glyph(narrow[rng() % narrow.size()], s));
            }
        }
        return c;
    };

    for (int iter = 0; iter < 300; ++iter) {
        Canvas oldf = random_canvas();
        // Derive `new` from `old` so most cells compare equal (realistic
        // damage), then scramble a few regions.
        Canvas newf = oldf;
        const int edits = 1 + static_cast<int>(rng() % 12);
        for (int i = 0; i < edits; ++i) {
            const std::int32_t x = static_cast<std::int32_t>(rng() % 23);
            const std::int32_t y = static_cast<std::int32_t>(rng() % 7);
            const Style s = random_style();
            if (rng() % 4 == 0 && x < 22) {
                newf.set_cell(Point{x, y},
                              Cell::wide_lead(wide[rng() % wide.size()], s));
            } else {
                newf.set_cell(Point{x, y},
                              glyph(narrow[rng() % narrow.size()], s));
            }
        }

        const DiffTransaction tx = avui::diff_frames(oldf, newf);

        // Structural checks on every emitted run.
        for (const auto& run : tx.runs) {
            ASSERT_FALSE(run.cells.empty());
            EXPECT_FALSE(run.cells.front().continuation)
                << "run begins inside a wide grapheme, iter " << iter;
            EXPECT_FALSE(run.cells.back().width == 2)
                << "run ends at a wide lead without its continuation, iter "
                << iter;
            for (const auto& c : run.cells) {
                EXPECT_TRUE(c.well_formed());
            }
        }
        EXPECT_EQ(tx.move_count(), tx.runs.size());

        Canvas applied = oldf;
        apply_transaction(applied, tx);
        ASSERT_EQ(applied, newf) << "apply(diff(old,new), old) != new at iter "
                                 << iter;
    }
}

} // namespace
