// Track distribution tests (§5.4.3, AVUI-LAY-003/004): worked examples for
// the resolution order, shrink order, minmax clamping, zero/negative
// extents, and seeded property tests for the two normative algebraic
// properties — sum-exactness and monotonicity.
#include <gtest/gtest.h>

#include <cstdint>
#include <numeric>
#include <random>
#include <vector>

#include <avui/layout/distribute.hpp>

namespace avui::layout {
namespace {

std::int32_t sum(const std::vector<std::int32_t>& v) {
    return std::accumulate(v.begin(), v.end(), 0);
}

TEST(LayoutDistribute, ResolutionOrderWorkedExample) {
    // §5.4.3 order: fixed -> percent (floor of the ORIGINAL extent) -> auto
    // (intrinsic) -> fr shares of what remains.
    const std::vector<Track> tracks = {
        {Length::cells(10), 0},   // fixed first
        {Length::percent(25), 0}, // floor(25% * 100) = 25
        {Length::auto_(), 20},    // intrinsic 20
        {Length::fr(1), 0},       // remainder: 100 - 55 = 45
    };
    const Distribution d = distribute(tracks, 100);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{10, 25, 20, 45}));
    EXPECT_FALSE(d.shrunk);
    EXPECT_FALSE(d.over_constrained);
    EXPECT_EQ(d.trailing_slack, 0);
}

TEST(LayoutDistribute, PercentFloorsAgainstOriginalExtent) {
    // floor(33% * 10) = 3 each; slack is unclaimed without an fr claimant.
    const std::vector<Track> tracks = {
        {Length::percent(33), 0},
        {Length::percent(33), 0},
        {Length::percent(33), 0},
    };
    const Distribution d = distribute(tracks, 10);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{3, 3, 3}));
    EXPECT_EQ(d.trailing_slack, 1); // AVUI-LAY-004: tracks+gaps+slack == 10
}

TEST(LayoutDistribute, FrRemainderDeclarationOrder) {
    // Equal weights: floor shares, the leftover cells land one at a time in
    // declaration order (§5.4.3) — 10 over three 1fr tracks -> 4,3,3.
    const std::vector<Track> tracks = {
        {Length::fr(1), 0}, {Length::fr(1), 0}, {Length::fr(1), 0}};
    const Distribution d = distribute(tracks, 10);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{4, 3, 3}));
}

TEST(LayoutDistribute, FrWeightedShares) {
    const std::vector<Track> tracks = {{Length::fr(1), 0}, {Length::fr(2), 0}};
    EXPECT_EQ(distribute(tracks, 9).extents,
              (std::vector<std::int32_t>{3, 6}));
    EXPECT_EQ(distribute(tracks, 3).extents,
              (std::vector<std::int32_t>{1, 2}));
}

TEST(LayoutDistribute, FillClaimsAllRemaining) {
    const std::vector<Track> tracks = {{Length::cells(10), 0},
                                       {Length::fill(), 0}};
    EXPECT_EQ(distribute(tracks, 30).extents,
              (std::vector<std::int32_t>{10, 20}));
    // Fill dominates practical fr weights ("a large weight", §5.4.1).
    const std::vector<Track> mixed = {{Length::fr(1), 0}, {Length::fill(), 0}};
    EXPECT_EQ(distribute(mixed, 50).extents,
              (std::vector<std::int32_t>{0, 50}));
    // Two fills split evenly.
    const std::vector<Track> two = {{Length::fill(), 0}, {Length::fill(), 0}};
    EXPECT_EQ(distribute(two, 9).extents, (std::vector<std::int32_t>{5, 4}));
}

TEST(LayoutDistribute, MinMaxClampsAuto) {
    const Length mm = Length::minmax(Length::auto_(), Bound{Bound::Unit::Cells, 5},
                                     Bound{Bound::Unit::Cells, 15});
    EXPECT_EQ(distribute({{mm, 3}, {Length::fr(1), 0}}, 40).extents,
              (std::vector<std::int32_t>{5, 35})); // intrinsic 3 -> min 5
    EXPECT_EQ(distribute({{mm, 20}, {Length::fr(1), 0}}, 40).extents,
              (std::vector<std::int32_t>{15, 25})); // intrinsic 20 -> max 15
}

TEST(LayoutDistribute, MinMaxCapsFrShareAndRedistributes) {
    const Length capped = Length::minmax(Length::fr(1), Bound{Bound::Unit::Cells, 0},
                                         Bound{Bound::Unit::Cells, 4});
    const Distribution d = distribute({{capped, 0}, {Length::fr(1), 0}}, 20);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{4, 16}));
}

TEST(LayoutDistribute, ShrinkOrderFrAutoPercentFixed) {
    // §5.4.3: over-constrained layouts shrink fr -> auto -> percent -> fixed.
    const std::vector<Track> tracks = {
        {Length::fr(1), 0},       // shrinks to 0 first
        {Length::auto_(), 10},    // then auto to 0
        {Length::percent(50), 0}, // floor(50% * 30) = 15, shrinks next
        {Length::cells(10), 0},   // fixed shrinks last
    };
    // desired: 0 + 10 + 15 + 10 = 35 > 30 -> deficit 5: fr already 0, auto
    // gives 5.
    const Distribution d = distribute(tracks, 30);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{0, 5, 15, 10}));
    EXPECT_TRUE(d.shrunk);
    EXPECT_FALSE(d.over_constrained);
}

TEST(LayoutDistribute, ShrinkReachesFixedAndReportsTooSmall) {
    // Two fixed tracks of 10 in 12 cells: the over-claiming class shares
    // what remains in proportion to its claims (6/6), and when even declared
    // minima exceed the extent the container reports too-small (§5.4.4).
    const std::vector<Track> tracks = {{Length::cells(10), 0},
                                       {Length::cells(10), 0}};
    const Distribution d = distribute(tracks, 12);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{6, 6}));
    EXPECT_FALSE(d.over_constrained);

    const Length floor8 = Length::minmax(Length::cells(10), Bound{Bound::Unit::Cells, 8},
                                         Bound{Bound::Unit::Cells, 10});
    const Distribution hard = distribute({{floor8, 0}, {floor8, 0}}, 10);
    EXPECT_TRUE(hard.over_constrained); // minima 8 + 8 > 10
    EXPECT_EQ(hard.extents, (std::vector<std::int32_t>{8, 8}));
}

TEST(LayoutDistribute, GapsConsumeExtentExactly) {
    const std::vector<Track> tracks = {
        {Length::auto_(), 5}, {Length::auto_(), 5}, {Length::auto_(), 5}};
    const Distribution d = distribute(tracks, 19, /*gap=*/1);
    EXPECT_EQ(d.extents, (std::vector<std::int32_t>{5, 5, 5}));
    // 15 tracks + 2 gaps + 2 slack == 19 exactly (AVUI-LAY-004).
    EXPECT_EQ(sum(d.extents) + 2 * 1 + d.trailing_slack, 19);
}

TEST(LayoutDistribute, ZeroAndNegativeAvailable) {
    const std::vector<Track> tracks = {{Length::cells(5), 0},
                                       {Length::auto_(), 3},
                                       {Length::fr(1), 0}};
    const Distribution zero = distribute(tracks, 0);
    EXPECT_EQ(zero.extents, (std::vector<std::int32_t>{0, 0, 0}));
    EXPECT_TRUE(zero.shrunk);
    EXPECT_FALSE(zero.over_constrained); // minima are all 0: sum-exact at 0
    const Distribution neg = distribute(tracks, -7); // treated as 0
    EXPECT_EQ(neg.extents, zero.extents);
}

TEST(LayoutDistribute, EmptyTrackList) {
    const Distribution d = distribute({}, 10);
    EXPECT_TRUE(d.extents.empty());
    EXPECT_EQ(d.trailing_slack, 10);
    EXPECT_FALSE(d.over_constrained);
}

// --- AVUI-LAY-004 property tests (seeded, deterministic) ---

// Well-formed random layouts: total percent per axis stays <= 100 (the
// monotonicity property's feasibility envelope; over-100% configurations
// are inherently non-monotonic in the percent floors and resolve through
// the deterministic shrink path instead). allow_percent=false restricts the
// mix to constant-claim tracks (cells/auto/fr/minmax-with-cells-bounds),
// whose claims do not vary with availability.
std::vector<Track> random_tracks(std::mt19937& rng, std::size_t n,
                                 bool allow_percent = true) {
    std::vector<Track> out;
    std::int32_t percent_budget = 100;
    for (std::size_t i = 0; i < n; ++i) {
        const std::uint32_t kind = rng() % (allow_percent ? 5u : 4u);
        switch (kind >= 4 ? 4 : (kind >= 1 && !allow_percent ? kind + 1 : kind)) {
        case 0:
            out.push_back({Length::cells(static_cast<std::int32_t>(rng() % 21)), 0});
            break;
        case 1: {
            const std::int32_t p =
                static_cast<std::int32_t>(rng() % (percent_budget + 1));
            percent_budget -= p;
            out.push_back({Length::percent(p), 0});
            break;
        }
        case 2:
            out.push_back({Length::auto_(), static_cast<std::int32_t>(rng() % 21)});
            break;
        case 3:
            out.push_back({Length::fr(static_cast<std::int32_t>(1 + rng() % 4)), 0});
            break;
        default: {
            // Occasional minmax wrapper.
            Track t{Length::auto_(), static_cast<std::int32_t>(rng() % 21)};
            const std::int32_t lo = static_cast<std::int32_t>(rng() % 6);
            const std::int32_t hi = lo + static_cast<std::int32_t>(rng() % 20);
            t.length = Length::minmax(t.length, Bound{Bound::Unit::Cells, lo},
                                      Bound{Bound::Unit::Cells, hi});
            out.push_back(t);
            break;
        }
        }
    }
    return out;
}

TEST(LayoutDistribute, PropertySumExactness) {
    std::mt19937 rng(0xA901);
    for (int iter = 0; iter < 300; ++iter) {
        const std::size_t n = 1 + rng() % 6;
        const auto tracks = random_tracks(rng, n);
        const std::int32_t gap = static_cast<std::int32_t>(rng() % 3);
        const std::int32_t available = static_cast<std::int32_t>(rng() % 401);
        const Distribution d = distribute(tracks, available, gap);
        for (const std::int32_t e : d.extents) {
            EXPECT_GE(e, 0); // non-negative integers (AVUI-LAY-001)
        }
        if (!d.over_constrained) {
            const std::int64_t gaps =
                gap * static_cast<std::int64_t>(n - 1);
            EXPECT_EQ(static_cast<std::int64_t>(sum(d.extents)) + gaps +
                          d.trailing_slack,
                      static_cast<std::int64_t>(available))
                << "iter " << iter;
        }
    }
}

TEST(LayoutDistribute, PropertyMonotonicity) {
    std::mt19937 rng(0xA902);
    for (int iter = 0; iter < 300; ++iter) {
        const std::size_t n = 1 + rng() % 6;
        // Constant-claim tracks only: percent claims vary with availability,
        // and simultaneous floor crossings can transfer cells between tracks
        // (documented AVUI-LAY-004 caveat; percent-only monotonicity is
        // covered by PropertyMonotonicityStructuredSweep instead).
        const auto tracks = random_tracks(rng, n, /*allow_percent=*/false);
        const std::int32_t gap = static_cast<std::int32_t>(rng() % 3);
        const std::int32_t base = static_cast<std::int32_t>(rng() % 200);
        // A larger terminal never shrinks a track (AVUI-LAY-004).
        const Distribution small = distribute(tracks, base, gap);
        const Distribution big = distribute(tracks, base + 1, gap);
        for (std::size_t i = 0; i < n; ++i) {
            EXPECT_GE(big.extents[i], small.extents[i]) << "iter " << iter
                                                        << " track " << i;
        }
    }
}

// Hammer the over-constrained boundary with constant-claim tracks: large
// fixed claims force the shrink path while availabilities sweep the full
// range, covering the transition into and out of the shrink region
// (AVUI-LAY-004).
TEST(LayoutDistribute, PropertyMonotonicityShrinkRegion) {
    std::mt19937 rng(0xA904);
    for (int iter = 0; iter < 200; ++iter) {
        std::vector<Track> tracks;
        const std::size_t nc = 1 + rng() % 3;
        for (std::size_t k = 0; k < nc; ++k) {
            tracks.push_back(
                {Length::cells(static_cast<std::int32_t>(rng() % 90)), 0});
        }
        if (rng() % 2 == 0) {
            tracks.push_back(
                {Length::auto_(), static_cast<std::int32_t>(rng() % 30)});
        }
        if (rng() % 2 == 0) {
            // Occasional minmax wrapper with cells bounds (constant claims).
            Track t{Length::cells(static_cast<std::int32_t>(rng() % 90)), 0};
            const std::int32_t lo = static_cast<std::int32_t>(rng() % 10);
            const std::int32_t hi = lo + static_cast<std::int32_t>(rng() % 40);
            t.length = Length::minmax(t.length, Bound{Bound::Unit::Cells, lo},
                                      Bound{Bound::Unit::Cells, hi});
            tracks.push_back(t);
        }
        std::vector<std::int32_t> prev;
        for (std::int32_t a = 0; a <= 200; ++a) {
            const Distribution d = distribute(tracks, a);
            for (std::size_t i = 0; i < tracks.size(); ++i) {
                if (!prev.empty()) {
                    EXPECT_GE(d.extents[i], prev[i])
                        << "iter " << iter << " avail " << a << " track " << i;
                }
            }
            prev = d.extents;
        }
    }
}

// Structured exhaustive sweep over the shrink region with total percent
// <= 100 (the well-formedness envelope). Tracks are restricted to cells and
// percent: both have fixed priority classes (cells first, then percent), so
// no lower-priority track's budget shifts when a percent floor crosses —
// only percent floors move, and each individual percent track stays
// monotonic (AVUI-LAY-004 caveat: auto/fr/fill tracks below a percent floor
// crossing can gain or lose cells and are excluded here).
TEST(LayoutDistribute, PropertyMonotonicityStructuredSweep) {
    for (const std::int32_t p1 : {5, 10, 25, 40}) {
        for (const std::int32_t p2 : {5, 15, 25, 35}) {
            if (p1 + p2 > 100) {
                continue;
            }
            for (const std::int32_t fixed : {0, 17, 43, 70}) {
                const std::vector<Track> tracks = {
                    {Length::percent(p1), 0},
                    {Length::cells(fixed), 0},
                    {Length::percent(p2), 0},
                    {Length::cells(23), 0},
                };
                std::vector<std::int32_t> prev;
                for (std::int32_t a = 0; a <= 200; ++a) {
                    const Distribution d = distribute(tracks, a, 1);
                    for (std::size_t i = 0; i < tracks.size(); ++i) {
                        if (!prev.empty()) {
                            ASSERT_GE(d.extents[i], prev[i])
                                << "p1=" << p1 << " p2=" << p2
                                << " fixed=" << fixed << " a=" << a
                                << " track=" << i;
                        }
                    }
                    prev = d.extents;
                }
            }
        }
    }
}

TEST(LayoutDistribute, PropertyDeterminism) {
    std::mt19937 rng(0xA903);
    for (int iter = 0; iter < 50; ++iter) {
        const auto tracks = random_tracks(rng, 1 + rng() % 6);
        const std::int32_t available = static_cast<std::int32_t>(rng() % 401);
        const Distribution a = distribute(tracks, available, 1);
        const Distribution b = distribute(tracks, available, 1);
        EXPECT_EQ(a.extents, b.extents);
        EXPECT_EQ(a.trailing_slack, b.trailing_slack);
        EXPECT_EQ(a.over_constrained, b.over_constrained);
    }
}

// The documented AVUI-LAY-003/004 tension: literal floor-share +
// declaration-order-leftover rounding is non-monotonic (weights 3,1,1,3 at
// remainders 5 -> 6); the implementation's per-cell smooth weighted rotation
// stays monotonic and within one cell of the fair share.
TEST(LayoutDistribute, ApportionmentMonotonicityCounterexample) {
    std::vector<Track> tracks;
    for (const std::int32_t w : {3, 1, 1, 3}) {
        tracks.push_back({Length::fr(w), 0});
    }
    std::vector<std::int32_t> prev = distribute(tracks, 0).extents;
    for (std::int32_t r = 1; r <= 64; ++r) {
        const std::vector<std::int32_t> cur = distribute(tracks, r).extents;
        EXPECT_EQ(sum(cur), r);
        for (std::size_t i = 0; i < 4; ++i) {
            EXPECT_GE(cur[i], prev[i]) << "r=" << r << " track " << i;
        }
        prev = cur;
    }
    // Within one cell of the fair share at r=6: shares 2.25/0.75/0.75/2.25.
    EXPECT_EQ(distribute(tracks, 6).extents,
              (std::vector<std::int32_t>{2, 1, 1, 2}));
}

} // namespace
} // namespace avui::layout
