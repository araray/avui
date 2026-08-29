// Cell invariants (Schema 5.2, AVUI-REN-002) and Canvas/Painter behavior
// (AVUI-REN-003/004): clipping, origin offset, wide-grapheme footprints.
#include <gtest/gtest.h>

#include <limits>

#include <avui/render/canvas.hpp>

namespace {

using avui::Attr;
using avui::Canvas;
using avui::Cell;
using avui::Painter;
using avui::PainterMode;
using avui::PaintError;
using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;

TEST(RenderCell, WideLeadContinuationInvariants) {
    const Cell lead = Cell::wide_lead("\xe4\xbd\xa0"); // U+4F60
    const Cell cont = Cell::wide_continuation();
    EXPECT_TRUE(lead.well_formed());
    EXPECT_TRUE(cont.well_formed());
    EXPECT_EQ(lead.width, 2);
    EXPECT_FALSE(lead.continuation);
    EXPECT_EQ(cont.width, 0);
    EXPECT_TRUE(cont.continuation);
    EXPECT_TRUE(cont.grapheme.empty()); // "" iff cont (Schema 5.2)

    Cell bad;
    bad.grapheme.clear(); // empty but not continuation
    EXPECT_FALSE(bad.well_formed());
    bad = Cell::blank();
    bad.width = 0;
    EXPECT_FALSE(bad.well_formed());
    bad = Cell::blank();
    bad.width = 3;
    EXPECT_FALSE(bad.well_formed());
}

TEST(RenderCell, HalfOverwriteClearsBothHalves) {
    Canvas canvas{Size{10, 3}};
    const Style s{};
    canvas.set_cell(Point{3, 1}, Cell::wide_lead("你", s));
    EXPECT_EQ(canvas.cell(Point{3, 1}).width, 2);
    EXPECT_TRUE(canvas.cell(Point{4, 1}).continuation);

    // Paint over the continuation half: the lead must be cleared too.
    Cell x;
    x.grapheme = "x";
    canvas.set_cell(Point{4, 1}, x);
    EXPECT_EQ(canvas.cell(Point{4, 1}).grapheme, "x");
    EXPECT_EQ(canvas.cell(Point{3, 1}), Cell::blank());

    // And the mirror: paint over the lead, continuation must be cleared.
    canvas.set_cell(Point{6, 1}, Cell::wide_lead("你", s));
    canvas.set_cell(Point{6, 1}, x);
    EXPECT_EQ(canvas.cell(Point{6, 1}).grapheme, "x");
    EXPECT_EQ(canvas.cell(Point{7, 1}), Cell::blank());
}

TEST(RenderCell, WideWriteOverNarrowPairIsAtomic) {
    Canvas canvas{Size{10, 1}};
    Cell a;
    a.grapheme = "a";
    Cell b;
    b.grapheme = "b";
    canvas.set_cell(Point{2, 0}, a);
    canvas.set_cell(Point{3, 0}, b);
    canvas.set_cell(Point{2, 0}, Cell::wide_lead("你"));
    EXPECT_EQ(canvas.cell(Point{2, 0}).width, 2);
    EXPECT_TRUE(canvas.cell(Point{3, 0}).continuation);
}

TEST(RenderCell, WideWriteClearsOverlappedOldFootprint) {
    Canvas canvas{Size{10, 1}};
    canvas.set_cell(Point{3, 0}, Cell::wide_lead("你")); // occupies 3-4
    // New wide lead at 4 covers the old continuation: old lead at 3 cleared.
    canvas.set_cell(Point{4, 0}, Cell::wide_lead("世"));
    EXPECT_EQ(canvas.cell(Point{3, 0}), Cell::blank());
    EXPECT_EQ(canvas.cell(Point{4, 0}).grapheme, "世");
    EXPECT_TRUE(canvas.cell(Point{5, 0}).continuation);

    // New wide lead whose continuation lands on an old wide lead.
    canvas.set_cell(Point{7, 0}, Cell::wide_lead("你")); // 7-8
    canvas.set_cell(Point{6, 0}, Cell::wide_lead("世")); // 6-7 over lead at 7
    EXPECT_TRUE(canvas.cell(Point{6, 0}).width == 2);
    EXPECT_TRUE(canvas.cell(Point{7, 0}).continuation);
    EXPECT_EQ(canvas.cell(Point{8, 0}), Cell::blank()); // old cont cleared
}

TEST(RenderCanvas, OutOfBoundsAccessThrows) {
    Canvas canvas{Size{4, 2}};
    EXPECT_THROW(canvas.cell(Point{4, 0}), std::out_of_range);
    EXPECT_THROW(canvas.cell(Point{0, -1}), std::out_of_range);
    EXPECT_THROW(canvas.set_cell(Point{0, 2}, Cell::blank()), std::out_of_range);
    EXPECT_NO_THROW(canvas.cell(Point{3, 1}));
}

TEST(RenderCanvas, TracksExplicitCoverageForOverlayComposition) {
    Canvas canvas{Size{8, 2}};
    EXPECT_FALSE(canvas.touched(Point{0, 0}));
    EXPECT_FALSE(canvas.touched_bounds().has_value());

    canvas.set_cell(Point{2, 0}, Cell::blank());
    canvas.set_cell(Point{5, 1}, Cell::wide_lead("你"));
    EXPECT_TRUE(canvas.touched(Point{2, 0}));
    EXPECT_TRUE(canvas.touched(Point{5, 1}));
    EXPECT_TRUE(canvas.touched(Point{6, 1}));
    EXPECT_FALSE(canvas.touched(Point{3, 0}));
    EXPECT_EQ(canvas.touched_bounds(), (Rect{2, 0, 5, 2}));

    Style dim;
    dim.attrs = dim.attrs.with(Attr::Dim);
    canvas.merge_style(dim);
    EXPECT_TRUE(canvas.cell(Point{5, 1}).style.attrs.has(Attr::Dim));
    EXPECT_TRUE(canvas.cell(Point{6, 1}).continuation);
    EXPECT_FALSE(canvas.touched(Point{0, 0}));
}

TEST(RenderPainter, OriginOffsetAndClip) {
    Canvas canvas{Size{20, 5}};
    Painter p{canvas, Rect{5, 2, 10, 2}}; // origin (5,2), clip [5,15)x[2,4)
    EXPECT_EQ(p.origin(), (Point{5, 2}));
    EXPECT_EQ(p.clip(), (Rect{5, 2, 10, 2}));

    Style red;
    red.fg = avui::Color::named(1);
    p.put(Point{0, 0}, "A", 1, red);
    EXPECT_EQ(canvas.cell(Point{5, 2}).grapheme, "A");
    EXPECT_EQ(canvas.cell(Point{5, 2}).style, red);

    p.put(Point{9, 1}, "B", 1, red); // last in-clip cell
    EXPECT_EQ(canvas.cell(Point{14, 3}).grapheme, "B");
}

TEST(RenderPainter, OutOfClipWritesDroppedAndCounted) {
    Canvas canvas{Size{20, 5}};
    Painter p{canvas, Rect{5, 2, 4, 2}};
    p.put(Point{-1, 0}, "X", 1, Style{});  // left of clip
    p.put(Point{4, 0}, "X", 1, Style{});   // right of clip
    p.put(Point{0, -1}, "X", 1, Style{});  // above
    p.put(Point{0, 2}, "X", 1, Style{});   // below
    p.put(Point{0, 0}, "Y", 1, Style{});   // inside
    EXPECT_EQ(p.dropped_writes(), 4);
    EXPECT_EQ(canvas.cell(Point{5, 2}).grapheme, "Y");
    // Nothing leaked outside the clip.
    for (std::int32_t y = 0; y < 5; ++y) {
        for (std::int32_t x = 0; x < 20; ++x) {
            if (Rect{5, 2, 4, 2}.contains(Point{x, y})) {
                continue;
            }
            EXPECT_EQ(canvas.cell(Point{x, y}), Cell::blank())
                << "leak at " << x << ',' << y;
        }
    }
}

TEST(RenderPainter, ClipClampedToCanvas) {
    Canvas canvas{Size{10, 4}};
    Painter p{canvas, Rect{8, 2, 10, 10}}; // extends past the canvas
    EXPECT_EQ(p.clip(), (Rect{8, 2, 2, 2}));
    p.put(Point{1, 1}, "Z", 1, Style{}); // rel -> (9,3), inside clamped clip
    EXPECT_EQ(canvas.cell(Point{9, 3}).grapheme, "Z");
}

TEST(RenderPainter, WideGraphemeSplitByClipEdgeIsDropped) {
    Canvas canvas{Size{10, 2}};
    Painter p{canvas, Rect{0, 0, 5, 2}};
    // Lead inside, continuation outside the clip: the whole write is dropped
    // (a wide grapheme is never split; AVUI-TXT-005).
    p.put(Point{4, 0}, "你", 2, Style{});
    EXPECT_EQ(p.dropped_writes(), 1);
    EXPECT_EQ(canvas.cell(Point{4, 0}), Cell::blank());

    // Fully inside: lead + continuation written.
    p.put(Point{3, 0}, "你", 2, Style{});
    EXPECT_EQ(canvas.cell(Point{3, 0}).width, 2);
    EXPECT_TRUE(canvas.cell(Point{4, 0}).continuation);
}

TEST(RenderPainter, FootprintClearingCrossesClipEdge) {
    // Interpretation (AVUI-REN-002): the anti-ghost clear may blank the other
    // half of an old wide grapheme one cell beyond the clip; new content
    // never lands outside the clip.
    Canvas canvas{Size{10, 2}};
    canvas.set_cell(Point{4, 0}, Cell::wide_lead("你")); // 4-5
    Painter p{canvas, Rect{0, 0, 5, 2}};                // clip ends at x=5
    Cell x;
    x.grapheme = "x";
    p.put(Point{4, 0}, "x", 1, Style{}); // paints over the lead
    EXPECT_EQ(canvas.cell(Point{4, 0}).grapheme, "x");
    EXPECT_EQ(canvas.cell(Point{5, 0}), Cell::blank()); // ghost cleared

    // Mirror: paint over the continuation half that sits inside the clip.
    Canvas canvas2{Size{10, 2}};
    canvas2.set_cell(Point{4, 0}, Cell::wide_lead("你")); // 4-5
    Painter p2{canvas2, Rect{5, 0, 5, 2}};                // clip starts at x=5
    p2.put(Point{0, 0}, "x", 1, Style{});                 // over continuation
    EXPECT_EQ(canvas2.cell(Point{5, 0}).grapheme, "x");
    EXPECT_EQ(canvas2.cell(Point{4, 0}), Cell::blank()); // lead cleared
}

TEST(RenderPainter, FillAndClearRespectClip) {
    Canvas canvas{Size{8, 3}};
    Style s;
    s.attrs = s.attrs | Attr::Reverse;
    Painter p{canvas, Rect{2, 1, 4, 2}};
    p.fill(Rect{-2, -1, 8, 4}, s); // deliberately overshoots on all sides
    EXPECT_EQ(p.dropped_writes(), 24u);
    for (std::int32_t y = 0; y < 3; ++y) {
        for (std::int32_t x = 0; x < 8; ++x) {
            const bool inside = Rect{2, 1, 4, 2}.contains(Point{x, y});
            EXPECT_EQ(canvas.cell(Point{x, y}).style.attrs.has(Attr::Reverse),
                      inside)
                << "at " << x << ',' << y;
        }
    }
}

TEST(RenderPainter, StrictModeRaisesForPutTextAndFillViolations) {
    Canvas canvas{Size{8, 3}};
    Painter put_painter{canvas, Rect{2, 1, 4, 2}, PainterMode::Strict};
    EXPECT_THROW(put_painter.put(Point{-1, 0}, "x", 1, Style{}), PaintError);
    EXPECT_THROW(put_painter.write_text(Point{3, 0}, "xx", Style{}),
                 PaintError);

    Painter fill_painter{canvas, Rect{2, 1, 4, 2}, PainterMode::Strict};
    EXPECT_THROW(fill_painter.fill(Rect{-1, 0, 2, 1}, Style{}), PaintError);
    EXPECT_NO_THROW(fill_painter.fill(Rect{0, 0, 4, 2}, Style{}));
    EXPECT_EQ(fill_painter.mode(), PainterMode::Strict);
}

TEST(RenderPainter, SubPainterRetainsAuditModeAndFoldsProductionCounts) {
    Canvas canvas{Size{8, 3}};
    Painter strict{canvas, Rect{0, 0, 8, 3}, PainterMode::Strict};
    Painter strict_child = strict.sub_painter(Rect{2, 1, 2, 1});
    EXPECT_EQ(strict_child.mode(), PainterMode::Strict);
    EXPECT_THROW(strict_child.put(Point{0, 0}, "x", 1, Style{}), PaintError);

    Painter production{canvas, Rect{0, 0, 8, 3}};
    Painter child = production.sub_painter(Rect{2, 1, 2, 1});
    child.fill(Rect{0, 0, 8, 3}, Style{});
    production.absorb_dropped(child.dropped_writes());
    EXPECT_EQ(production.dropped_writes(), 22u);
}

TEST(RenderPainter, LocalPainterUsesSurfaceRelativeCoordinates) {
    Canvas canvas{Size{8, 3}};
    Painter root{canvas, Rect{0, 0, 8, 3}};
    Painter local = root.local_painter(Rect{3, 1, 2, 1});
    EXPECT_EQ(local.origin(), (Point{3, 1}));
    EXPECT_EQ(local.clip(), (Rect{3, 1, 2, 1}));
    local.put(Point{0, 0}, "a", 1, Style{});
    local.put(Point{1, 0}, "b", 1, Style{});
    EXPECT_EQ(canvas.cell(Point{3, 1}).grapheme, "a");
    EXPECT_EQ(canvas.cell(Point{4, 1}).grapheme, "b");
}

TEST(RenderPainter, ExtremeCoordinatesAreAuditedWithoutIntegerOverflow) {
    Canvas canvas{Size{4, 2}};
    Painter far{canvas,
                Rect{std::numeric_limits<std::int32_t>::max(), 0,
                     std::numeric_limits<std::int32_t>::max(), 1}};
    EXPECT_TRUE(far.clip().empty());
    far.put(Point{0, 0}, "x", 1, Style{});
    EXPECT_EQ(far.dropped_writes(), 1u);

    Painter low{canvas,
                Rect{std::numeric_limits<std::int32_t>::min(), 0, 1, 1}};
    EXPECT_NO_THROW(low.clear());
    low.write_text(Point{std::numeric_limits<std::int32_t>::max(), 0}, "ab",
                   Style{});
    EXPECT_EQ(low.dropped_writes(), 2u);

    Painter strict{canvas, Rect{0, 0, 4, 2}, PainterMode::Strict};
    Painter child = strict.sub_painter(
        Rect{std::numeric_limits<std::int32_t>::max(), 0,
             std::numeric_limits<std::int32_t>::max(), 1});
    EXPECT_THROW(child.put(Point{0, 0}, "x", 1, Style{}), PaintError);
}

TEST(RenderPainter, WriteText) {
    // Real text engine (AVUI-TXT-001): UAX #29 clusters, UAX #11 widths.
    Canvas canvas{Size{10, 1}};
    Painter p{canvas, Rect{0, 0, 10, 1}};
    p.write_text(Point{0, 0}, "ab\xe4\xbd\xa0" "c", Style{}); // "ab你c"
    EXPECT_EQ(canvas.cell(Point{0, 0}).grapheme, "a");
    EXPECT_EQ(canvas.cell(Point{1, 0}).grapheme, "b");
    EXPECT_EQ(canvas.cell(Point{2, 0}).grapheme, "你");
    EXPECT_EQ(canvas.cell(Point{2, 0}).width, 2);
    EXPECT_TRUE(canvas.cell(Point{3, 0}).continuation);
    EXPECT_EQ(canvas.cell(Point{4, 0}).grapheme, "c");
}

TEST(RenderPainter, WriteTextClusters) {
    // Combining marks attach to their base; emoji ZWJ sequence is one
    // width-2 cluster (AVUI-TXT-001).
    Canvas canvas{Size{10, 1}};
    Painter p{canvas, Rect{0, 0, 10, 1}};
    p.write_text(Point{0, 0},
                 "e\xcc\x81"                       // e + combining acute
                 "\xf0\x9f\x91\xa8\xe2\x80\x8d\xf0\x9f\x91\xa9", // 👨‍👩
                 Style{});
    EXPECT_EQ(canvas.cell(Point{0, 0}).grapheme, "e\xcc\x81");
    EXPECT_EQ(canvas.cell(Point{0, 0}).width, 1);
    EXPECT_EQ(canvas.cell(Point{1, 0}).grapheme,
              "\xf0\x9f\x91\xa8\xe2\x80\x8d\xf0\x9f\x91\xa9");
    EXPECT_EQ(canvas.cell(Point{1, 0}).width, 2);
    EXPECT_TRUE(canvas.cell(Point{2, 0}).continuation);
}

} // namespace
