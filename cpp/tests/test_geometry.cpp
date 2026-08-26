// Geometry: half-open rect algebra, intersection/contains, negative
// rejection (AVUI-DOM-003).
#include <gtest/gtest.h>

#include <avui/core/geometry.hpp>

namespace {

TEST(Geometry, SizeRejectsNegativeDimensions) {
    EXPECT_THROW(avui::Size(-1, 5), std::invalid_argument);
    EXPECT_THROW(avui::Size(5, -1), std::invalid_argument);
    EXPECT_THROW((avui::Rect{0, 0, -2, 4}), std::invalid_argument);
    EXPECT_NO_THROW(avui::Size(0, 0));
}

TEST(Geometry, HalfOpenBounds) {
    const avui::Rect r{10, 20, 5, 3}; // [10,15) x [20,23)
    EXPECT_EQ(r.left(), 10);
    EXPECT_EQ(r.right(), 15);
    EXPECT_EQ(r.top(), 20);
    EXPECT_EQ(r.bottom(), 23);

    EXPECT_TRUE(r.contains(avui::Point{10, 20}));  // top-left inclusive
    EXPECT_TRUE(r.contains(avui::Point{14, 22}));  // last cell inside
    EXPECT_FALSE(r.contains(avui::Point{15, 22})); // right edge exclusive
    EXPECT_FALSE(r.contains(avui::Point{14, 23})); // bottom edge exclusive
    EXPECT_FALSE(r.contains(avui::Point{9, 20}));
}

TEST(Geometry, Intersection) {
    const avui::Rect a{0, 0, 10, 10};
    const avui::Rect b{5, 5, 10, 10};
    EXPECT_EQ(a.intersection(b), (avui::Rect{5, 5, 5, 5}));
    EXPECT_TRUE(a.intersects(b));

    const avui::Rect disjoint{20, 20, 2, 2};
    EXPECT_FALSE(a.intersects(disjoint));
    EXPECT_TRUE(a.intersection(disjoint).empty());

    // Edge-touching rects do not intersect (half-open).
    const avui::Rect edge{10, 0, 5, 5};
    EXPECT_FALSE(a.intersects(edge));
    EXPECT_TRUE(a.intersection(edge).empty());
}

TEST(Geometry, ContainsRect) {
    const avui::Rect outer{0, 0, 10, 10};
    const avui::Rect inner{2, 2, 4, 4};
    const avui::Rect sticking_out{8, 8, 5, 5};
    EXPECT_TRUE(outer.contains(inner));
    EXPECT_TRUE(outer.contains(outer));
    EXPECT_FALSE(outer.contains(sticking_out));
}

TEST(Geometry, ZeroSizedRectsAreEmpty) {
    const avui::Rect z{3, 3, 0, 0};
    EXPECT_TRUE(z.empty());
    EXPECT_FALSE(z.contains(avui::Point{3, 3}));
    EXPECT_FALSE(z.intersects(avui::Rect{0, 0, 100, 100}));
}

} // namespace
