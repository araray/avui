// DamageSet: bound K=16, merge threshold 1.25x, 60% full-frame promotion,
// epoch/theme promotion (AVUI-REN-010), spec §5.2.6 worked example.
#include <gtest/gtest.h>

#include <avui/render/damage.hpp>

namespace {

using avui::DamageSet;
using avui::Rect;
using avui::Size;

TEST(RenderDamage, SpecWorkedExample) {
    // The §5.2.6 coalescing walkthrough, rect for rect. Viewport 80x24.
    DamageSet d{Size{80, 24}};
    d.add(Rect{70, 0, 8, 1}); // R1 clock label
    EXPECT_EQ(d.rects(), std::vector<Rect>({Rect{70, 0, 8, 1}}));

    d.add(Rect{2, 6, 40, 3}); // R2 table rows; no merge (684 > 1.25*128)
    EXPECT_EQ(d.rects(),
              std::vector<Rect>({Rect{70, 0, 8, 1}, Rect{2, 6, 40, 3}}));

    d.add(Rect{2, 9, 20, 1}); // R3 merges into R2 (160 <= 1.25*140)
    EXPECT_EQ(d.rects(),
              std::vector<Rect>({Rect{70, 0, 8, 1}, Rect{2, 6, 40, 4}}));

    d.add(Rect{60, 20, 6, 2}); // R4 notification icon; no merge
    EXPECT_EQ(d.rects(),
              std::vector<Rect>(
                  {Rect{70, 0, 8, 1}, Rect{2, 6, 40, 4}, Rect{60, 20, 6, 2}}));

    // Total damaged area 8 + 160 + 12 = 180, below 60% of 1920.
    EXPECT_EQ(d.damaged_area(), 180);
    EXPECT_FALSE(d.full());
}

TEST(RenderDamage, MergeThresholdBoundary) {
    DamageSet d{Size{80, 24}};
    d.add(Rect{0, 0, 4, 1});
    d.add(Rect{6, 0, 4, 1}); // bbox area 10 == 1.25 * 8 exactly: merges (<=)
    ASSERT_EQ(d.rects().size(), 1u);
    EXPECT_EQ(d.rects().front(), (Rect{0, 0, 10, 1}));

    DamageSet e{Size{80, 24}};
    e.add(Rect{0, 0, 4, 1});
    e.add(Rect{7, 0, 4, 1}); // bbox area 11 > 1.25 * 8: no merge
    EXPECT_EQ(e.rects().size(), 2u);
}

TEST(RenderDamage, CascadeMerge) {
    DamageSet d{Size{80, 24}};
    d.add(Rect{0, 0, 4, 1});
    d.add(Rect{8, 0, 4, 1}); // separate: bbox 12 > 1.25*8=10
    EXPECT_EQ(d.rects().size(), 2u);
    d.add(Rect{4, 0, 2, 1}); // bridges: bbox {0,0,6,1}=6 <= 1.25*6 -> merge,
                             // then cascades with {8,0,4,1}: bbox 12 <= 12.5
    ASSERT_EQ(d.rects().size(), 1u);
    EXPECT_EQ(d.rects().front(), (Rect{0, 0, 12, 1}));
}

TEST(RenderDamage, RectBoundPromotesToFull) {
    // 17 mutually unmergeable single cells exceed K = 16 -> full frame.
    DamageSet d{Size{80, 24}};
    for (std::int32_t i = 0; i < 16; ++i) {
        d.add(Rect{i * 4, 0, 1, 1}); // gaps of 3: bbox 4 > 1.25*2, no merge
        ASSERT_FALSE(d.full()) << "promoted early at i=" << i;
    }
    d.add(Rect{64, 0, 1, 1}); // the 17th rect
    EXPECT_TRUE(d.full());
    EXPECT_EQ(d.rects(), std::vector<Rect>({Rect{0, 0, 80, 24}}));
    EXPECT_EQ(d.damaged_area(), 80 * 24);
}

TEST(RenderDamage, AreaPromotionAbove60Percent) {
    DamageSet d{Size{10, 10}}; // viewport area 100
    d.add(Rect{0, 0, 10, 6});  // 60 cells = exactly 60%: no promotion
    EXPECT_FALSE(d.full());
    d.add(Rect{0, 6, 1, 1});   // 61 > 60: promote
    EXPECT_TRUE(d.full());
}

TEST(RenderDamage, ForcedPromotionAndReset) {
    DamageSet d{Size{80, 24}};
    d.add(Rect{0, 0, 1, 1});
    d.promote_full(); // geometry-epoch bump (AVUI-BCK-011) or theme change
                      // (AVUI-STY-007)
    EXPECT_TRUE(d.full());
    d.add(Rect{5, 5, 2, 2}); // stays full
    EXPECT_TRUE(d.full());
    d.reset();
    EXPECT_FALSE(d.full());
    EXPECT_TRUE(d.empty());
}

TEST(RenderDamage, ClippingAndEmptyRects) {
    DamageSet d{Size{10, 5}};
    d.add(Rect{-3, -2, 5, 4}); // clips to {0,0,2,2}
    EXPECT_EQ(d.rects(), std::vector<Rect>({Rect{0, 0, 2, 2}}));
    d.add(Rect{0, 0, 0, 4});   // empty: ignored
    d.add(Rect{100, 100, 3, 3}); // fully outside: ignored
    EXPECT_EQ(d.rects().size(), 1u);
    EXPECT_EQ(d.damaged_area(), 4);
}

} // namespace
